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
import math
import re
import tempfile
import unittest
from pathlib import Path

try:
    import dukpy
except ImportError:  # pragma: no cover
    dukpy = None

from astropy import constants as const
from airmass_gui.site import build_site
from airmass_gui.workspace import new_workspace
from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body

VEGA_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "simbad_vega.txt"

# Expected Vega zero-point flux densities in W m^-2 um^-1, computed
# from the per-band Vega f_nu(0) and pivot wavelength. U-I:
# Bessell & Murphy 2011 (arXiv:1112.2698, Table 3 and Table 5,
# read 2026-11-28) give the AB_nu offsets U +0.771, B -0.138,
# V -0.023, R +0.160, I +0.402, applied to the AB anchor 3631 Jy
# (ABMAG = -2.5 log(F_nu) - 48.60, F_nu in erg cm^-2 s^-1 Hz^-1)
# with their V(Vega) = 0.03, at the Table 5 pivots. J-H-K: the
# synthetic-Vega 2MASS zero points 1594, 1024, 666.7 Jy at
# 1.235, 1.662, 2.159 um (Cohen, Wheaton & Megeath 2003,
# arXiv:astro-ph/0304350, Table 2, read 2026-11-28; cross-checked
# against Maiz Apellaniz & Pantaleoni Gonzalez 2021's Vega 2MASS
# zero points, arXiv:1807.11686, within ~0.05 mag). 1 Jy =
# 1e-26 W m^-2 Hz^-1.
_AB_ANCHOR_JY = 3631.0
_VEGA_V_MAG = 0.03

def _fl(jy, um):
    """The zero-point F_lambda in W m^-2 um^-1 from f_nu in Jy."""
    return jy * 1e-26 * const.c.value / (um * 1e-6) ** 2 * 1e-6

FL = {
    "U": _fl(_AB_ANCHOR_JY * 10 ** (-0.4 * (0.771 + _VEGA_V_MAG)),
             0.3597),
    "B": _fl(_AB_ANCHOR_JY * 10 ** (-0.4 * (-0.138 + _VEGA_V_MAG)),
             0.4377),
    "V": _fl(_AB_ANCHOR_JY * 10 ** (-0.4 * (-0.023 + _VEGA_V_MAG)),
             0.5488),
    "R": _fl(_AB_ANCHOR_JY * 10 ** (-0.4 * (0.160 + _VEGA_V_MAG)),
             0.6515),
    "I": _fl(_AB_ANCHOR_JY * 10 ** (-0.4 * (0.402 + _VEGA_V_MAG)),
             0.7981),
    "J": _fl(1594.0, 1.235),
    "H": _fl(1024.0, 1.662),
    "K": _fl(666.7, 2.159),
}

def _js_exp(v):
    """Format v like JavaScript's toExponential(3).

    Three digits after the decimal point, with the exponent
    written with the fewest digits (3.914e-8, not 3.914e-08).
    """
    mantissa, exponent = ("%.3e" % v).split("e")
    return mantissa + "e" + str(int(exponent))

def _vega_model_mags():
    """The fitted model's synthetic magnitudes for the Vega fixture.

    Replicates the page's fit arithmetic in Python: searches the
    embedded grid for the minimum-chi^2 model (keys in the page's
    cool-to-hot, low-to-high log g order, a tie keeping the cooler,
    lower log g model), then N = (R/d)^2 is the least-squares
    scaling of the winning model to the fixture's J, H, K
    magnitudes, each weight w = 1/sigma_F^2 with sigma_F =
    ln(10) * 0.4 * F * sigma_mag, F the band's Vega zero point (FL)
    scaled by 10^(-0.4 * mag); the model magnitude of a band is
    -2.5 log10(N * M_band / F_band), M_band the model's per-band
    flux. This is an independent check of the page's fitted-model
    synthetic photometry.

    :returns: (mags, n, chi2, meta, flux): mags maps each of U, B,
        V, R, I, J, H, K to the model magnitude formatted to three
        decimals; n the scaling; chi2 the fit's chi^2; meta the
        winning model's key, family, teff_k, and logg; flux the
        winning model's per-band flux, W m^-2 um^-1 per unit
        stellar surface area, in U-K order.
    """
    import airmass_gui
    grid = json.loads(
        Path(airmass_gui.__file__).with_name("sed_model_grid.json")
        .read_text(encoding="utf-8"))
    order = "UBVRIJHK"
    data = {"J": (-0.177, 0.206), "H": (-0.029, 0.146),
            "K": (0.129, 0.186)}

    def _fit_one(flux):
        nF = nM = 0.0
        for b, (mag, err) in data.items():
            f = FL[b] * 10 ** (-0.4 * mag)
            m = flux[order.index(b)]
            w = 1.0 / (math.log(10) * 0.4 * f * err) ** 2
            nF += w * f * m
            nM += w * m * m
        n = nF / nM
        chi2 = 0.0
        for b, (mag, err) in data.items():
            f = FL[b] * 10 ** (-0.4 * mag)
            m = flux[order.index(b)]
            w = 1.0 / (math.log(10) * 0.4 * f * err) ** 2
            chi2 += w * (f - n * m) ** 2
        return n, chi2

    keys = sorted(grid["models"].keys(),
                  key=lambda k: (int(k.split("-")[0]),
                                 float(k.split("-")[1])))
    best_key = None
    best = None
    for key in keys:
        n, chi2 = _fit_one(grid["models"][key]["band_flux"])
        if best is None or chi2 < best[1]:
            best_key = key
            best = (n, chi2)
    n, chi2 = best
    model = grid["models"][best_key]
    flux = model["band_flux"]
    mags = {b: "%.3f" % (-2.5 * math.log10(
        n * flux[order.index(b)] / FL[b])) for b in order}
    return mags, n, chi2, {"key": best_key, "family": model["family"],
                           "teff_k": model["teff_k"],
                           "logg": model["logg"]}, flux


SEDMAG_BANDS = "UBVRIJHK"

# The record's effective wavelengths in um, the U-K bands at their
# zero-point pivots (SED_BAND_WAVELENGTHS and SED_VEGA_ZEROPOINTS
# agree on these).
SEDMAG_UM = {"U": 0.3597, "B": 0.4377, "V": 0.5488, "R": 0.6515,
             "I": 0.7981, "J": 1.235, "H": 1.662, "K": 2.159}

SED_HEADER = ("Band|Wavelength (\u00b5m)|Magnitude|Model magnitude|"
              "F\u03bb (W m\u207b\u00b2 \u00b5m\u207b\u00b9)|"
              "Model F\u03bb (W m\u207b\u00b2 \u00b5m\u207b\u00b9)|"
              "\u03bbF\u03bb (W m\u207b\u00b2)|Model \u03bbF\u03bb "
              "(W m\u207b\u00b2)|Uncertainty|Reference")

CSV_HEADER = ("band,wavelength_um,magnitude,magnitude_err,"
              "model_magnitude,flux_wm2_um,model_flux_wm2_um,"
              "fluxlam_wm2,model_fluxlam_wm2")


def _sed_flux_cells(band, mag, n, flux, table):
    """The four flux cells of one SED table or CSV row.

    The observed F_lambda is the band's Vega zero point (FL)
    scaled by 10^(-0.4 * mag), lambda F_lambda the same times the
    record's effective wavelength (SEDMAG_UM); the model's are the
    fit scaling N times the model's per-band flux, lambda F_lambda
    at the zero-point pivot. Printed in the page's
    toExponential(3); where the target has no usable fit (flux
    None) they are the table's dashes or the CSV's empty strings.

    :param str band: A U-K band letter.
    :param float mag: The record's magnitude in the band.
    :param float n: The fit scaling N (ignored without a fit).
    :param list|None flux: The winning model's per-band flux
        (U-K order), or None for no usable fit.
    :param bool table: True for the table's dash style, False for
        the CSV's empty style.
    :returns: list: The four flux cells.
    """
    if flux is None:
        return ["-"] * 4 if table else [""] * 4
    fl = FL[band] * 10 ** (-0.4 * mag)
    mfl = n * flux[SEDMAG_BANDS.index(band)]
    return [_js_exp(fl), _js_exp(mfl), _js_exp(fl * SEDMAG_UM[band]),
            _js_exp(mfl * SEDMAG_UM[band])]


def _sed_row(band, um, mag, err, mags, n, flux, ref):
    """One SED table row, ten cells joined with "|" the way the
    driver's __rowTexts joins its cells.

    The cells are the band, the record's effective wavelength
    (um), the magnitude, the model magnitude (mags, a dash
    without a fit), the four flux cells (_sed_flux_cells), the
    uncertainty, and the reference, formatted the way the page's
    String() does.

    :param str band: A U-K band letter.
    :param str um: The record's effective wavelength in um, or
        "-" where the record lacks one.
    :param str mag: The magnitude cell.
    :param str err: The uncertainty cell, or "-" where the record
        lacks one.
    :param dict mags: _vega_model_mags's mags, or {} for no fit.
    :param float n: The fit scaling N (ignored without a fit).
    :param list|None flux: The winning model's per-band flux, or
        None for no usable fit.
    :param str ref: The reference cell.
    :returns: str: The row's cells joined with "|".
    """
    return "|".join([band, um, mag, mags.get(band, "-")]
                    + _sed_flux_cells(band, float(mag), n, flux, True)
                    + [err, ref])


def _sed_csv_row(band, um, mag, err, mags, n, flux):
    """One SED CSV row, nine cells joined with ",".

    The cells are band, wavelength_um, magnitude, magnitude_err,
    model_magnitude, flux_wm2_um, model_flux_wm2_um, fluxlam_wm2,
    and model_fluxlam_wm2; empty where the record lacks a value or
    the target has no usable fit, the flux cells as
    _sed_flux_cells' (the record's um for the observed lambda
    F_lambda, the zero-point pivot for the model's).

    :param str band: A U-K band letter.
    :param str um: The record's effective wavelength in um, or ""
        where the record lacks one.
    :param str mag: The magnitude.
    :param str err: The uncertainty, or "" where the record lacks
        one.
    :param dict mags: _vega_model_mags's mags, or {} for no fit.
    :param float n: The fit scaling N (ignored without a fit).
    :param list|None flux: The winning model's per-band flux, or
        None for no usable fit.
    :returns: str: The row's cells joined with ",".
    """
    cells = [band, um, mag, err, mags.get(band, "")]
    if flux is None:
        cells += ["", "", "", ""]
        return ",".join(cells)
    fl = FL[band] * 10 ** (-0.4 * float(mag))
    mfl = n * flux[SEDMAG_BANDS.index(band)]
    cells += [_js_exp(fl), _js_exp(mfl),
              _js_exp(fl * float(um)), _js_exp(mfl * SEDMAG_UM[band])]
    return ",".join(cells)


# The no-fit "Other" target's rows: V has the record's fluxes but
# no model's (dashes in the table, empties in the CSV); XX has no
# effective wavelength and no zero point, so every flux cell is
# missing.
OTHER_V_FL = FL["V"] * 10 ** (-0.4 * 0.03)
OTHER_V_ROW = "|".join(
    ["V", "0.5488", "0.03", "-", _js_exp(OTHER_V_FL), "-",
     _js_exp(OTHER_V_FL * 0.5488), "-", "0.02", "Simbad"])
OTHER_XX_ROW = "|".join(
    ["XX", "-", "1.5", "-", "-", "-", "-", "-", "-", "Simbad"])
OTHER_V_CSV = ",".join(
    ["V", "0.5488", "0.03", "0.02", "", _js_exp(OTHER_V_FL), "",
     _js_exp(OTHER_V_FL * 0.5488), ""])
OTHER_XX_CSV = ",".join(
    ["XX", "", "1.5", "", "", "", "", "", ""])

def _red_model_fit():
    """The fitted model's synthetic magnitudes for the red target.

    An independent re-computation in Python of the page's
    model-spectrum fit arithmetic (the same grid search and
    least-squares scaling as _vega_model_mags, which it mirrors)
    for the synthetic cool target the driver uses to check the
    model's plotting in the magnitude units: J, H, and K
    magnitudes 0.0, 0.03, 0.10, each with a 0.02 error, which fit
    a cool model whose U-V magnitudes lie far outside the
    target's own plotted range.

    Returns
    -------
    mags : dict
        Each of U, B, V, R, I, J, H, K mapped to the model
        magnitude, formatted to three decimals.
    n : float
        The least-squares scaling N = (R/d)^2 of the winning model.
    meta : dict
        The winning model's key, family, teff_k, and logg.
    """
    import airmass_gui
    grid = json.loads(
        Path(airmass_gui.__file__).with_name("sed_model_grid.json")
        .read_text(encoding="utf-8"))
    order = "UBVRIJHK"
    data = {"J": (0.0, 0.02), "H": (0.03, 0.02), "K": (0.10, 0.02)}

    def _fit_one(flux):
        nF = nM = 0.0
        for b, (mag, err) in data.items():
            f = FL[b] * 10 ** (-0.4 * mag)
            m = flux[order.index(b)]
            w = 1.0 / (math.log(10) * 0.4 * f * err) ** 2
            nF += w * f * m
            nM += w * m * m
        n = nF / nM
        chi2 = 0.0
        for b, (mag, err) in data.items():
            f = FL[b] * 10 ** (-0.4 * mag)
            m = flux[order.index(b)]
            w = 1.0 / (math.log(10) * 0.4 * f * err) ** 2
            chi2 += w * (f - n * m) ** 2
        return n, chi2

    keys = sorted(grid["models"].keys(),
                  key=lambda k: (int(k.split("-")[0]),
                                 float(k.split("-")[1])))
    best_key = None
    best = None
    for key in keys:
        n, chi2 = _fit_one(grid["models"][key]["band_flux"])
        if best is None or chi2 < best[1]:
            best_key = key
            best = (n, chi2)
    n, chi2 = best
    model = grid["models"][best_key]
    flux = model["band_flux"]
    mags = {b: "%.3f" % (-2.5 * math.log10(
        n * flux[order.index(b)] / FL[b])) for b in order}
    return mags, n, {"key": best_key, "family": model["family"],
                     "teff_k": model["teff_k"],
                     "logg": model["logg"]}

DRIVER = r"""
var __driverDone = false;
var __driverError = null;
var __probe = { noTargetsStatus: "", queryingShown: false, status: "",
                rows: [], simbad: 0, stored: null, plotted: 0, csv: "",
                blob: null, rows2: [], simbad2: 0, plotted2: 0, csv2: "",
                simbadRepeat: 0, plottedRepeat: 0,
                sedH800: "", sedH200: "", sedH2000: "",
                dragCh0: null, sedSizeH: null, sedStyleH: "",
                redFirstFill: null, redBg: false, redFg: false,
                redRect: false,
                optVals: [], optLabels: [],
                togetherQuerying: false, togetherStatus: "",
                togetherArcs: 0, togetherLegend: [], togetherSections: [],
                togetherSimbad: 0, togetherChartShown: false,
                siriusStored: null,
                sepChartHidden: false, sepSections: [], sepArcs: 0,
                sepCanvasW: [],
                sepNSec: 0, sepHasChks: [], sepEdgeHas: [],
                sepModelOn: 0, sepModelOff: 0,
                sepModelOpt0: null, sepModelOpt0Revert: null,
                sepLinesOff: 0, sepLinesOn: 0,
                sepLinesOpt0: null, sepLinesOpt0Revert: null,
                sepEdgeKind: null, sepEdgeIdx: null, sepEdgeH0: null,
                sepEdgeClientH0: null, sepEdgeOptH: null,
                sepEdgeStyleH: "", sepEdgeClampMax: null,
                sepEdgeClampMin: null, sepEdgeDragAfter: null,
                rangeUmin: null, rangeUmax: null, rangeGmin: null,
                rangeGmax: null, linesChkDefault: null,
                sedLinesDefault: null, lineDashOn: [], lineToOn: 0,
                lineToOff: 0, dashOnOff: null,
                sedLinesAfterToggle: null, sedLinesAfterRevert: null,
                togetherLineOn: 0, togetherLineOff: 0,
                allCsv: "", allCsvName: null,
                unitsOpts: [], unitsDefault: null,
                nsUnitsJunk: null, nsUnitsFlux: null,
                zpF606W: null, zpF814W: null, zpU: null,
                zpV: null, zpJ: null, zpK: null,
                yvalFlux: null, yvalFluxLam: null, rangeFluxNull: null,
                fluxPlotted: null, fluxRange: null, fluxStatus: "",
                fluxUnitsNote: "", fluxLabels: [], vegaFluxPlotted: null,
                vegaFluxStatus: "", vegaFluxNote: [],
                unitsAfterToggle: null, unitsAfterRevert: null,
                edgeHasHandler: null, edgeKind: null, edgeH0: null,
                edgeSedSizeH: null, edgeStyleH: "", edgeDragAfter: null,
                edgeClampMin: null, edgeClampMax: null,
                hoverPts: 0, hoverShown: null, hoverText: null,
                hoverTopDelta: null, hoverMissShown: "",
                hoverAfterLeave: "",
                togetherHoverPts: 0, togetherHoverText: null,
                fluxHoverPts: 0, fluxHoverText: null,
                selWidths: null,
                modelChkDefault: null, sedModelDefault: null,
                sedModelAfterToggle: null, sedModelAfterRevert: null,
                modelCurveFluxOn: 0, modelCurveFluxOff: 0,
                noSpecNote: "", decSpecFit: null,
                refCell: null, refCell2: null,
                redRangePlain: null, redRangeModel: null,
                redModelAlpha: 0, redModelDash: [],
                redModelPts: 0, redModelPt: null,
                redModelTooltip: null, redFirstIsObserved: null };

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
    for (var j = 0; j < tr.children.length; j++) {
      var td = tr.children[j];
      // Browser textContent includes the child anchor's text; the
      // stub's per-element textContent does not.
      cells.push(td.children.length ? td.children[0].textContent
                                    : td.textContent);
    }
    out.push(cells.join("|"));
  }
  return out;
}

function __lastRefCell() {
  var wrap = $("sed-table-wrap");
  if (!wrap.children.length) return null;
  var table = wrap.children[0];
  if (table.children.length < 2) return null;
  var tr = table.children[1];
  var td = tr.children[tr.children.length - 1];
  if (td.children.length) {
    var a = td.children[0];
    return { text: a.textContent, href: a.href, target: a.target };
  }
  return { text: td.textContent, href: null, target: null };
}

async function __main() {
  var __sc = $("sed-chart");
  if (!__sc.getContext)
    __sc.getContext = function () { return __ctx; };
  var __g2dLog = [];
  var __fs;
  Object.defineProperty(__ctx, "fillStyle", {
    get: function () { return __fs; },
    set: function (v) { __fs = v; __g2dLog.push(["fillStyle", v]); }
  });
  var __fr0 = __ctx.fillRect;
  __ctx.fillRect = function (a, b, c, d) {
    __g2dLog.push(["fillRect", a, b, c, d]);
    __fr0(a, b, c, d);
  };

  var __dashLog = [];
  var __sl0 = __ctx.setLineDash;
  __ctx.setLineDash = function (d) {
    __dashLog.push(d ? d.length : 0);
    return __sl0.apply(__ctx, arguments);
  };
  var __ltLog = [];
  var __lt0 = __ctx.lineTo;
  __ctx.lineTo = function (x, y) {
    __ltLog.push([x, y]);
    return __lt0(x, y);
  };

  __fetchLog.length = 0;
  sedRecordCache = {};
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
  __probe.refCell = __lastRefCell();
  __probe.simbad = __simbadCount();
  __probe.stored = state.objects[0].fluxes;
  __probe.plotted = drawSedCanvas(
      sedBands(state.objects[0].fluxes), state.objects[0].color);

  // ---- axis padding + dashed connector lines ----
  __probe.linesChkDefault = !!$("sed-lines-chk").checked;
  __probe.sedLinesDefault = state.options.sedLines;
  var __vb = sedBands(state.objects[0].fluxes)
      .filter(function (b) { return b.um != null; });
  var __vr = sedPlotRange(__vb);
  __probe.rangeUmin = __vr.umin;
  __probe.rangeUmax = __vr.umax;
  __probe.rangeGmin = __vr.gmin;
  __probe.rangeGmax = __vr.gmax;

  __dashLog.length = 0;
  __ltLog.length = 0;
  drawSedCanvas(__vb, state.objects[0].color);
  __probe.lineDashOn = __dashLog.slice();
  __probe.lineToOn = __ltLog.length;

  __dashLog.length = 0;
  __ltLog.length = 0;
  state.options.sedLines = false;
  drawSedCanvas(__vb, state.objects[0].color);
  __probe.lineToOff = __ltLog.length;
  __probe.dashOnOff = __dashLog.length;
  state.options.sedLines = true;

  $("sed-lines-chk").checked = false;
  $("sed-lines-chk").__handlers.change
      .call($("sed-lines-chk"), { type: "change" });
  __probe.sedLinesAfterToggle = state.options.sedLines;
  $("sed-lines-chk").checked = true;
  $("sed-lines-chk").__handlers.change
      .call($("sed-lines-chk"), { type: "change" });
  __probe.sedLinesAfterRevert = state.options.sedLines;

  // ---- model fit checkbox ----
  __probe.modelChkDefault = !!$("sed-model-chk").checked;
  __probe.sedModelDefault = state.options.sedModel;
  var __ga;
  var __alphaLog = [];
  Object.defineProperty(__ctx, "globalAlpha", {
    get: function () { return __ga; },
    set: function (v) { __ga = v; __alphaLog.push(v); }
  });
  state.options.sedUnits = "flux";
  __alphaLog.length = 0;
  drawSedCanvas(sedBands(state.objects[0].fluxes),
               state.objects[0].color, null,
               sedModelForObj(state.objects[0]));
  __probe.modelCurveFluxOn = __alphaLog
      .filter(function (v) { return v === 0.45; }).length;
  $("sed-model-chk").checked = false;
  $("sed-model-chk").__handlers.change
      .call($("sed-model-chk"), { type: "change" });
  __probe.sedModelAfterToggle = state.options.sedModel;
  __alphaLog.length = 0;
  drawSedCanvas(sedBands(state.objects[0].fluxes),
               state.objects[0].color, null,
               sedModelForObj(state.objects[0]));
  __probe.modelCurveFluxOff = __alphaLog
      .filter(function (v) { return v === 0.45; }).length;
  $("sed-model-chk").checked = true;
  $("sed-model-chk").__handlers.change
      .call($("sed-model-chk"), { type: "change" });
  __probe.sedModelAfterRevert = state.options.sedModel;
  state.options.sedUnits = "mag";
  // ---- the fitted model in the magnitude units ----
  var __red = { name: "Red", color: "#4d90fe",
                fluxes: { J: { value: 0.0, err: 0.02 },
                          H: { value: 0.03, err: 0.02 },
                          K: { value: 0.10, err: 0.02 } } };
  var __redModel = sedModelForObj(__red);
  var __redBands = sedBands(__red.fluxes);
  __probe.redRangePlain = sedPlotRange(__redBands, "mag");
  __probe.redRangeModel = sedPlotRange(
      __redBands, "mag",
      [{ curve: __redModel.curve, N: __redModel.fit.N,
         mags: sedModelMags(__redModel) }]);
  var __redLines = state.options.sedLines;
  state.options.sedLines = false;
  __alphaLog.length = 0;
  __dashLog.length = 0;
  drawSedCanvas(__redBands, __red.color, null, __redModel);
  state.options.sedLines = __redLines;
  __probe.redModelAlpha = __alphaLog
      .filter(function (v) { return v === 0.45; }).length;
  __probe.redModelDash = __dashLog.slice();
  var __rpts = __sc.__sedPts || [];
  var __rmodel = __rpts.filter(function (p) { return p.model; });
  __probe.redModelPts = __rmodel.length;
  __probe.redModelPt = __rmodel.length
      ? JSON.parse(JSON.stringify(__rmodel[0])) : null;
  __probe.redModelTooltip = __probe.redModelPt
      ? sedTooltipText(__probe.redModelPt) : null;
  __probe.redFirstIsObserved = !(__rpts.length && __rpts[0].model);
  __probe.decSpecFit = sedModelForObj({ spec: "G2V",
                                        fluxes: state.objects[0].fluxes,
                                        plx: 130.23, plxErr: 0.36 })
      ? "ok" : "null";

  __probe.csv = sedCsv(state.objects[0], 0, sedModelForObj(state.objects[0]));
  __blobs.length = 0;
  $("sed-csv-btn").click();
  for (var sp2 = 0; sp2 < 20 && __blobs.length === 0; sp2++)
    await Promise.resolve();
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
  for (var sp1 = 0; sp1 < 20; sp1++) await Promise.resolve();
  __probe.rows2 = __rowTexts();
  __probe.refCell2 = __lastRefCell();
  __probe.simbad2 = __simbadCount();
  __probe.plotted2 = drawSedCanvas(
      sedBands(state.objects[1].fluxes), state.objects[1].color);
  __probe.csv2 = sedCsv(state.objects[1], 1, sedModelForObj(state.objects[1]));
  __probe.noSpecNote = $("sed-status").textContent;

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

  // ---- resizable, themed SED canvas ----
  state.options.sedTarget = "0";
  __sc.clientWidth = 800;
  __sc.clientHeight = 0;
  sedSizeH = null;
  sizeSedCanvas();
  __probe.sedH800 = __sc.style.height;
  __sc.clientWidth = 200;
  sizeSedCanvas();
  __probe.sedH200 = __sc.style.height;
  __sc.clientWidth = 2000;
  sizeSedCanvas();
  __probe.sedH2000 = __sc.style.height;
  __sc.clientWidth = 800;
  sizeSedCanvas();
  __sc.clientHeight = parseInt(__sc.style.height, 10);
  var __panel = $("sed-panel");
  __panel.clientWidth = 800;
  __panel.clientHeight = 700;
  __panel.getBoundingClientRect = function () {
    return { left: 0, top: 0, width: 800, height: 700 };
  };
  __panel.__handlers.mousedown.call(__panel, {
    button: 0, clientX: 795, clientY: 695,
    preventDefault: function () {}
  });
  __probe.dragCh0 = dragState ? dragState.ch0 : null;
  (__winAll["mousemove"] || []).forEach(function (fn) {
    fn({ clientX: 795, clientY: 775 });
  });
  __probe.sedSizeH = sedSizeH;
  __probe.sedStyleH = __sc.style.height;
  (__winAll["mouseup"] || []).forEach(function (fn) { fn({}); });
  // ---- SED plot bottom-edge drag handle ----
  __sc.clientHeight = parseInt(__sc.style.height, 10);
  var __edge = $("sed-edge");
  __probe.edgeHasHandler = !!(
      __edge && __edge.__handlers && __edge.__handlers.mousedown);
  if (__probe.edgeHasHandler) {
    __edge.__handlers.mousedown.call(__edge, {
      button: 0, clientY: 100, preventDefault: function () {} });
    __probe.edgeKind = dragState ? dragState.kind : null;
    __probe.edgeH0 = dragState ? dragState.h0 : null;
    (__winAll["mousemove"] || []).forEach(function (fn) {
      fn({ clientY: 130 });
    });
    __probe.edgeSedSizeH = sedSizeH;
    __probe.edgeStyleH = __sc.style.height;
    (__winAll["mouseup"] || []).forEach(function (fn) { fn({}); });
    __probe.edgeDragAfter = dragState;
    __edge.__handlers.mousedown.call(__edge, {
      button: 0, clientY: 100, preventDefault: function () {} });
    (__winAll["mousemove"] || []).forEach(function (fn) {
      fn({ clientY: -100000 });
    });
    __probe.edgeClampMin = sedSizeH;
    (__winAll["mousemove"] || []).forEach(function (fn) {
      fn({ clientY: 1000000 });
    });
    __probe.edgeClampMax = sedSizeH;
    (__winAll["mouseup"] || []).forEach(function (fn) { fn({}); });
  }
  __g2dLog.length = 0;
  applyTheme("red");
  updateSedPanel();
  for (var sp3 = 0; sp3 < 20; sp3++) await Promise.resolve();
  var firstFill = null, sawFg = false, sawRect = false;
  __g2dLog.forEach(function (e) {
    if (e[0] === "fillStyle") {
      if (firstFill === null) firstFill = e[1];
      if (e[1] === THEMES.red.fg) sawFg = true;
    } else if (e[0] === "fillRect") sawRect = true;
  });
  __probe.redFirstFill = firstFill;
  __probe.redBg = (firstFill === THEMES.red.bg);
  __probe.redFg = sawFg;
  __probe.redRect = sawRect;

  // ---- SED point hover tooltip ----
  var __findTip = function () {
    var kids = $("sed-panel").children, t = null;
    for (var ti = 0; ti < kids.length; ti++)
      if (kids[ti].className === "sed-tooltip") t = kids[ti];
    return t;
  };
  var __pts = __sc.__sedPts || [];
  __probe.hoverPts = __pts.length;
  if (__pts.length && __sc.__handlers && __sc.__handlers.mousemove) {
    var __hp = __pts[0];
    __sc.__handlers.mousemove.call(__sc,
        { clientX: __hp.x, clientY: __hp.y });
    var __tip = __findTip();
    __probe.hoverShown = __tip ? __tip.style.display : null;
    __probe.hoverText = __tip ? __tip.textContent : null;
    __probe.hoverTopDelta = (__tip && __tip.style.top !== ""
        ? parseFloat(__tip.style.top) - __hp.y : null);
    __sc.__handlers.mousemove.call(__sc,
        { clientX: __hp.x + 200, clientY: __hp.y + 200 });
    __tip = __findTip();
    __probe.hoverMissShown = __tip ? __tip.style.display : "";
    if (__sc.__handlers.mouseleave)
      __sc.__handlers.mouseleave.call(__sc, {});
    __tip = __findTip();
    __probe.hoverAfterLeave = __tip ? __tip.style.display : "";
  }

  // ---- All targets (together / separate) ----
  var __arcLog = [];
  __ctx.arc = function () { __arcLog.push(1); };
  var __ftLog = [];
  __ctx.fillText = function (s) { __ftLog.push(s); };

  refreshSedTargets();
  var __sel = $("sed-target");
  for (var oi = 0; oi < __sel.children.length; oi++) {
    __probe.optVals.push(__sel.children[oi].value);
    __probe.optLabels.push(__sel.children[oi].textContent);
  }

  state.objects.push({
    name: "Sirius", ra: "07 45 03.6", dec: "-16 42 58",
    color: "#4dd2ff"
  });

  function __sedSections() {
    var wrap = $("sed-table-wrap");
    var out = [];
    for (var i = 0; i < wrap.children.length; i++) {
      var sec = { name: "", status: "", canvas: false,
                 canvasH: "", rows: -1 };
      for (var j = 0; j < wrap.children[i].children.length; j++) {
        var c = wrap.children[i].children[j];
        if (c.tagName === "H3") sec.name = (c.children.length
              && c.children[0].tagName === "A")
        ? c.children[0].textContent : c.textContent;
        if (c.className === "sed-target-status")
          sec.status = c.textContent;
        if (c.tagName === "CANVAS") {
          sec.canvas = true;
          sec.canvasH = c.style.height;
        }
        if (c.tagName === "TABLE") sec.rows = c.children.length;
      }
      out.push(sec);
    }
    return out;
  }

  // together: all four targets on one canvas with a legend; the
  // photometry-less Sirius is looked up (one new fetch) and stored.
  state.options.sedTarget = "together";
  __arcLog.length = 0;
  __ftLog.length = 0;
  updateSedPanel();
  __probe.togetherQuerying =
      $("sed-status").textContent.indexOf("Querying") !== -1;
  for (var t1 = 0; t1 < 200 &&
       $("sed-status").textContent.indexOf("Querying") !== -1; t1++)
    await Promise.resolve();
  __probe.togetherStatus = $("sed-status").textContent;
  __probe.togetherArcs = __arcLog.length;
  __probe.togetherLegend = __ftLog.filter(function (s) {
    return s === "Vega" || s === "Other" || s === "Sirius";
  });
  __probe.togetherSections = __sedSections();
  __probe.togetherSimbad = __simbadCount();
  __probe.togetherChartShown = $("sed-chart").style.display !== "none";
  __probe.siriusStored = state.objects[3].fluxes;

  var __mpts = $("sed-chart").__sedPts || [];
  __probe.togetherHoverPts = __mpts.length;
  if (__mpts.length &&
      $("sed-chart").__handlers && $("sed-chart").__handlers.mousemove) {
    $("sed-chart").__handlers.mousemove.call($("sed-chart"),
        { clientX: __mpts[0].x, clientY: __mpts[0].y });
    var __tip2 = null;
    var __kids2 = $("sed-panel").children;
    for (var ti2 = 0; ti2 < __kids2.length; ti2++)
      if (__kids2[ti2].className === "sed-tooltip")
        __tip2 = __kids2[ti2];
    __probe.togetherHoverText = __tip2 ? __tip2.textContent : null;
  }

  // together connector lines: each series connects its own points
  // (7 + 0 + 7 + 7 for Vega, Other, Vega, Sirius).
  state.options.sedLines = false;
  __arcLog.length = 0;
  __ltLog.length = 0;
  updateSedPanel();
  for (var t4 = 0; t4 < 100 && __arcLog.length < 25; t4++)
    await Promise.resolve();
  __probe.togetherLineOff = __ltLog.length;
  state.options.sedLines = true;
  __arcLog.length = 0;
  __ltLog.length = 0;
  updateSedPanel();
  for (var t5 = 0; t5 < 100 && __arcLog.length < 25; t5++)
    await Promise.resolve();
  __probe.togetherLineOn = __ltLog.length;

  // separate: one canvas and table per target; the main chart is
  // hidden. The per-target canvases are connected to the panel
  // before they draw, so each reads the panel's width (900 px once
  // connected in the stub) and takes the proportional height (450
  // px with no manual height set).
  state.options.sedTarget = "separate";
  sedSizeH = null;
  __arcLog.length = 0;
  var __mkCanvas = document.createElement;
  document.createElement = function (tag) {
    var el = __mkCanvas(tag);
    if (tag === "canvas") {
      Object.defineProperty(el, "clientWidth", {
        get: function () {
          var p = el.parentElement;
          while (p) {
            if (p === $("sed-table-wrap")) return 900;
            p = p.parentElement;
          }
          return 0;
        }
      });
    }
    return el;
  };
  updateSedPanel();
  for (var t2 = 0; t2 < 20 && __arcLog.length === 0; t2++)
    await Promise.resolve();
  __probe.sepChartHidden = $("sed-chart").style.display === "none";
  __probe.sepSections = __sedSections();
  __probe.sepArcs = __arcLog.length;
  var __sw = $("sed-table-wrap");
  for (var si = 0; si < __sw.children.length; si++) {
    var sk = __sw.children[si].children;
    for (var sj = 0; sj < sk.length; sj++)
      if (sk[sj].tagName === "CANVAS")
        __probe.sepCanvasW.push(sk[sj].width);
  }

  // CSV in the sentinel mode: one block per target with photometry.
  state.options.sedTarget = "together";
  __blobs.length = 0;
  var __lastAnchor = null;
  var __bAppend = document.body.appendChild.bind(document.body);
  document.body.appendChild = function (el) {
    if (el.tagName === "A") __lastAnchor = el;
    return __bAppend(el);
  };
  $("sed-csv-btn").click();
  for (var sp4 = 0; sp4 < 20 && __blobs.length === 0; sp4++)
    await Promise.resolve();
  __probe.allCsv = __blobs.length ? __blobs[0].text : "";
  __probe.allCsvName = __lastAnchor ? String(__lastAnchor.download) : null;
  document.body.appendChild = __bAppend;

  // ---- units selector: magnitudes / F_lambda / lambda F_lambda ----
  var __us = $("sed-units");
  __probe.unitsDefault = state.options.sedUnits;
  if (__us && typeof sedFluxZeroUm === "function") {
    for (var uo = 0; uo < __us.children.length; uo++)
      __probe.unitsOpts.push([__us.children[uo].value,
                              __us.children[uo].textContent]);
    __probe.nsUnitsJunk = normalizeState(
        { options: { sedUnits: "junk" }, objects: [] })
        .options.sedUnits;
    __probe.nsUnitsFlux = normalizeState(
        { options: { sedUnits: "flux" }, objects: [] })
        .options.sedUnits;
    __probe.zpF606W = sedFluxZeroUm("F606W");
    __probe.zpF814W = sedFluxZeroUm("F814W");
    __probe.zpU = sedFluxZeroUm("U");
    __probe.zpV = sedFluxZeroUm("V");
    __probe.zpJ = sedFluxZeroUm("J");
    __probe.zpK = sedFluxZeroUm("K");
    var __fl = { band: "V", um: 0.5488, mag: 8.0, err: 0.05 };
    __probe.yvalFlux = sedYVal(__fl, "flux");
    __probe.yvalFluxLam = sedYVal(__fl, "fluxlam");
    __probe.rangeFluxNull = sedPlotRange(
        [{ band: "W1", um: 3.35, mag: 10.0 },
         { band: "F606W", um: 0.606, mag: 12.0 }], "flux");
    state.objects.push({
      name: "FluxT", ra: "00 00 00", dec: "+00 00 00",
      color: "#123456",
      fluxes: { F606W: { value: 8.0, err: 0.05 },
                F814W: { value: 7.5, err: 0.04 } }
    });
    var __fi = state.objects.length - 1;
    state.options.sedTarget = String(__fi);
    state.options.sedUnits = "flux";
    updateSedPanel();
    for (var sp5 = 0; sp5 < 20; sp5++) await Promise.resolve();
    var __fb = sedBands(state.objects[__fi].fluxes);
    __probe.fluxPlotted = drawSedCanvas(__fb, state.objects[__fi].color);
    __probe.fluxRange = sedPlotRange(
        sedBands(state.objects[0].fluxes), "flux");
    __probe.fluxStatus = $("sed-status").textContent;
    __probe.fluxUnitsNote = $("sed-units-note").textContent;
    __ftLog.length = 0;
    drawSedCanvas(__fb, state.objects[__fi].color);
    __probe.fluxLabels = __ftLog.slice();
    state.options.sedTarget = "0";
    state.options.sedUnits = "flux";
    updateSedPanel();
    for (var sp6 = 0; sp6 < 20; sp6++) await Promise.resolve();
    __probe.vegaFluxPlotted = drawSedCanvas(
        sedBands(state.objects[0].fluxes), state.objects[0].color);
    __probe.vegaFluxStatus = $("sed-status").textContent;
    __ftLog.length = 0;
    drawSedCanvas(sedBands(state.objects[0].fluxes),
                  state.objects[0].color);
    __probe.vegaFluxNote = __ftLog.slice();
    __us.value = "fluxlam";
    __us.__handlers.change.call(__us, { type: "change" });
    __probe.unitsAfterToggle = state.options.sedUnits;
    __us.value = "mag";
    __us.__handlers.change.call(__us, { type: "change" });
    __probe.unitsAfterRevert = state.options.sedUnits;

    // ---- all-units hover tooltip: the Vega U point ----
    state.options.sedTarget = "0";
    state.options.sedUnits = "mag";
    updateSedPanel();
    for (var sp7 = 0; sp7 < 20; sp7++) await Promise.resolve();
    var __fh = __sc.__sedPts || [];
    __probe.fluxHoverPts = __fh.length;
    if (__fh.length && __sc.__handlers && __sc.__handlers.mousemove) {
      __sc.__handlers.mousemove.call(__sc,
          { clientX: __fh[0].x, clientY: __fh[0].y });
      var __tip3 = null;
      var __kids3 = $("sed-panel").children;
      for (var ti3 = 0; ti3 < __kids3.length; ti3++)
        if (__kids3[ti3].className === "sed-tooltip") __tip3 = __kids3[ti3];
      __probe.fluxHoverText = __tip3 ? __tip3.textContent : null;
    }
    state.options.sedTarget = "0";
    updateSedPanel();

    // ---- per-target Lines/Model-fit + edge drag (separate view) ----
    state.options.sedTarget = "separate";
    state.options.sedUnits = "mag";
    state.options.sedLines = true;
    state.options.sedModel = true;
    sedSizeH = null;
    updateSedPanel();
    for (var tb = 0; tb < 300; tb++) {
      if (!sedSeparateSections.length) { await Promise.resolve(); continue; }
      var __settled = true;
      for (var rc2 = 0; rc2 < sedSeparateSections.length; rc2++)
        if (!sedSeparateSections[rc2].status.textContent)
          { __settled = false; break; }
      if (__settled) break;
      await Promise.resolve();
    }
    __probe.sepNSec = sedSeparateSections.length;
    __probe.sepHasChks = [];
    __probe.sepEdgeHas = [];
    for (var sc1 = 0; sc1 < sedSeparateSections.length; sc1++) {
      var __secl1 = sedSeparateSections[sc1];
      __probe.sepHasChks.push(!!(__secl1.linesChk && __secl1.modelChk));
      var __ed1 = null;
      for (var ek1 = 0; ek1 < __secl1.el.children.length; ek1++)
        if (String(__secl1.el.children[ek1].className)
            .indexOf("sed-target-edge") >= 0)
          __ed1 = __secl1.el.children[ek1];
      __probe.sepEdgeHas.push(!!(__ed1 && __ed1.__handlers
                                 && __ed1.__handlers.mousedown));
    }
    var __s0 = sedSeparateSections[0];
    // per-section model fit toggle (section 0 = Vega, flux units)
    state.options.sedUnits = "flux";
    __alphaLog.length = 0;
    drawSedCanvas(__s0.bands, __s0.color, __s0.canvas,
                  sedModelForObj(__s0.obj), sedSectionOpts(0));
    __probe.sepModelOn = __alphaLog
        .filter(function (v) { return v === 0.45; }).length;
    __s0.modelChk.checked = false;
    __s0.modelChk.__handlers.change.call(__s0.modelChk, { type: "change" });
    __probe.sepModelOpt0 = sedSeparateOpts[0].model;
    __alphaLog.length = 0;
    drawSedCanvas(__s0.bands, __s0.color, __s0.canvas,
                  sedModelForObj(__s0.obj), sedSectionOpts(0));
    __probe.sepModelOff = __alphaLog
        .filter(function (v) { return v === 0.45; }).length;
    __s0.modelChk.checked = true;
    __s0.modelChk.__handlers.change.call(__s0.modelChk, { type: "change" });
    __probe.sepModelOpt0Revert = sedSeparateOpts[0].model;
    // per-section lines toggle (section 0 = Vega, mag units)
    state.options.sedUnits = "mag";
    __s0.linesChk.checked = false;
    __s0.linesChk.__handlers.change.call(__s0.linesChk, { type: "change" });
    __probe.sepLinesOpt0 = sedSeparateOpts[0].lines;
    __dashLog.length = 0;
    drawSedCanvas(__s0.bands, __s0.color, __s0.canvas,
                  sedModelForObj(__s0.obj), sedSectionOpts(0));
    __probe.sepLinesOff = __dashLog.length;
    __s0.linesChk.checked = true;
    __s0.linesChk.__handlers.change.call(__s0.linesChk, { type: "change" });
    __probe.sepLinesOpt0Revert = sedSeparateOpts[0].lines;
    __dashLog.length = 0;
    drawSedCanvas(__s0.bands, __s0.color, __s0.canvas,
                  sedModelForObj(__s0.obj), sedSectionOpts(0));
    __probe.sepLinesOn = __dashLog.length;
    // per-section edge drag
    var __s0c = __s0.canvas;
    __s0c.clientHeight = parseInt(__s0c.style.height, 10);
    __probe.sepEdgeClientH0 = __s0c.clientHeight;
    var __ed0 = null;
    for (var ek0 = 0; ek0 < __s0.el.children.length; ek0++)
      if (String(__s0.el.children[ek0].className)
          .indexOf("sed-target-edge") >= 0)
        __ed0 = __s0.el.children[ek0];
    __ed0.__handlers.mousedown.call(__ed0, {
      button: 0, clientY: 100, preventDefault: function () {} });
    __probe.sepEdgeKind = dragState ? dragState.kind : null;
    __probe.sepEdgeIdx = dragState ? dragState.idx : null;
    __probe.sepEdgeH0 = dragState ? dragState.h0 : null;
    (__winAll["mousemove"] || []).forEach(function (fn) {
      fn({ clientY: 200 });
    });
    __probe.sepEdgeOptH = sedSeparateOpts[0].sizeH;
    __probe.sepEdgeStyleH = __s0c.style.height;
    (__winAll["mousemove"] || []).forEach(function (fn) {
      fn({ clientY: 1000000 });
    });
    __probe.sepEdgeClampMax = sedSeparateOpts[0].sizeH;
    (__winAll["mousemove"] || []).forEach(function (fn) {
      fn({ clientY: -1000000 });
    });
    __probe.sepEdgeClampMin = sedSeparateOpts[0].sizeH;
    (__winAll["mouseup"] || []).forEach(function (fn) { fn({}); });
    __probe.sepEdgeDragAfter = dragState;
    state.options.sedTarget = "0";
    state.options.sedUnits = "mag";
    updateSedPanel();

    // ---- target select widths: windows, calendar, finding, sed ----
    refreshTargetSelect($("windows-target"), "0");
    refreshTargetSelect($("calendar-target"), "0");
    refreshFindingTargets();
    refreshSedTargets();
    __probe.selWidths = {
      windows: $("windows-target").style.width || null,
      calendar: $("calendar-target").style.width || null,
      finding: $("finding-target").style.width || null,
      sed: $("sed-target").style.width || null
    };
  }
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
        """Build the page once and precompute the stubbed script.

        The stub text and the page script are computed here, but the
        JS interpreter is created per test in setUp: re-evaluating
        the async driver repeatedly in one Duktape heap leaves stale
        async continuations that the garbage collector resumes inside
        later runs, so driver runs from about the 24th on fail with a
        null rejection.
        """
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        cls.script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        cls.fixture = VEGA_FIXTURE.read_text(encoding="utf-8")
        cls.stubs_str = (
            STUBS
            .replace("__ALL_IDS__", json.dumps(cls.all_ids))
            .replace("__TZ_TABLE__", json.dumps(
                {"UTC": 0, "America/Phoenix": -7}))
            # Raw sim-id record text (no JSON layer on the Simbad path).
            .replace("__SIMBAD_BODY__", json.dumps(cls.fixture))
            .replace("__SED_GRID_BODY__", sed_grid_stub_body())
            .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
            # Double encoding: the page JSON.parses the stub text result.
            .replace("__OPEN_METEO_BODY__", json.dumps(json.dumps({}))))

    def setUp(self):
        """Start a fresh interpreter with the stubs and page script."""
        self.interp = dukpy.JSInterpreter()
        self.interp.evaljs(self.__class__.stubs_str + ";\n0")
        self.interp.evaljs(self.__class__.script + ";\n0")

    def _driver_result(self):
        """Run the SED driver; return the probe report as a dict."""
        self.interp.evaljs(DRIVER + ";\n0")
        self.assertTrue(self.interp.evaljs("__driverDone === true"),
                        "driver did not finish")
        err = self.interp.evaljs("__driverError")
        self.assertIsNone(err, "driver error: %s" % err)
        return json.loads(self.interp.evaljs("JSON.stringify(__probe)"))

    def test_sed_panel_vega(self):
        """First use looks Vega up once, plots all 8 bands, and exports CSV.

        The status line carries the model-spectrum fit (the record's
        J, H, K magnitudes and 130.23 +/- 0.36 mas parallax fit the
        10000 K, log g 5.0 model over J, H, K and derive the
        radius). The table lists each band's observed and model
        F_lambda and lambda F_lambda (the record's Vega-system
        fluxes and the fit scaling times the model's per-band
        flux), and the CSV carries the same in its flux_wm2_um,
        model_flux_wm2_um, fluxlam_wm2, and model_fluxlam_wm2
        columns plus the # Model: header line; the no-fit "Other"
        target shows the observed fluxes where the band has a zero
        point and dashes or empty cells where it does not or the
        fit is missing.
        """
        mags, n, chi2, meta, flux = _vega_model_mags()
        info = self._driver_result()
        self.assertEqual(info["noTargetsStatus"],
                         "Add a target to plot its SED.")
        self.assertTrue(info["queryingShown"],
                        "no 'Querying' status while the lookup is in flight")
        self.assertIn(
            "Model spectrum (Teff, log g fitted): %s %d K "
            "(log g %.1f, [Fe/H] 0.0)"
            % (meta["family"], meta["teff_k"], meta["logg"]),
            info["status"])
        self.assertIn("J, H, K", info["status"])
        self.assertIn("R = ", info["status"])
        self.assertNotIn("The model curve plots in the flux units.",
                         info["status"])
        self.assertEqual(info["rows"], [
            SED_HEADER,
            _sed_row("U", "0.3597", "0.03", "-", mags, n, flux,
                     "2002yCat.2237....0D"),
            _sed_row("B", "0.4377", "0.03", "-", mags, n, flux,
                     "2002yCat.2237....0D"),
            _sed_row("V", "0.5488", "0.03", "-", mags, n, flux,
                     "2002yCat.2237....0D"),
            _sed_row("R", "0.6515", "0.07", "-", mags, n, flux,
                     "2002yCat.2237....0D"),
            _sed_row("I", "0.7981", "0.1", "-", mags, n, flux,
                     "2002yCat.2237....0D"),
            _sed_row("J", "1.235", "-0.177", "0.206", mags, n, flux,
                     "2003yCat.2246....0C"),
            _sed_row("H", "1.662", "-0.029", "0.146", mags, n, flux,
                     "2003yCat.2246....0C"),
            _sed_row("K", "2.159", "0.129", "0.186", mags, n, flux,
                     "2003yCat.2246....0C"),
        ])
        self.assertEqual(info["simbad"], 1,
                         "expected exactly one Simbad fetch")
        self.assertEqual(info["stored"], {
            "U": {"value": 0.03, "err": None,
                  "ref": "2002yCat.2237....0D"},
            "B": {"value": 0.03, "err": None,
                  "ref": "2002yCat.2237....0D"},
            "V": {"value": 0.03, "err": None,
                  "ref": "2002yCat.2237....0D"},
            "R": {"value": 0.07, "err": None,
                  "ref": "2002yCat.2237....0D"},
            "I": {"value": 0.1, "err": None,
                  "ref": "2002yCat.2237....0D"},
            "J": {"value": -0.177, "err": 0.206,
                  "ref": "2003yCat.2246....0C"},
            "H": {"value": -0.029, "err": 0.146,
                  "ref": "2003yCat.2246....0C"},
            "K": {"value": 0.129, "err": 0.186,
                  "ref": "2003yCat.2246....0C"},
        })
        self.assertEqual(info["plotted"], 8)
        for token in (
            "# Target: Vega",
            "# Coordinates: 18:36:56.34 / +38:47:01.28 "
            "(ICRS J2000, or of date with a stored ephemeris)",
            "# Photometry: CDS Simbad (lookup for Vega)",
            "# Model (Teff, log g fitted): %s %d K (log g %.1f, "
            "[Fe/H] 0.0); \u03c7\u00b2/dof %.2f/2 over J, H, K; "
            "N = (R/d)\u00b2 = %s"
            % (meta["family"], meta["teff_k"], meta["logg"],
               chi2 / 2.0, _js_exp(n)),
            CSV_HEADER,
            _sed_csv_row("U", "0.3597", "0.03", "", mags, n, flux),
            _sed_csv_row("V", "0.5488", "0.03", "", mags, n, flux),
            _sed_csv_row("J", "1.235", "-0.177", "0.206", mags, n, flux),
            _sed_csv_row("K", "2.159", "0.129", "0.186", mags, n, flux),
        ):
            self.assertIn(token, info["csv"])
        self.assertEqual(info["blob"]["type"], "text/csv")
        self.assertEqual(info["blob"]["text"], info["csv"])
        # A target with stored photometry plots without another fetch;
        # a band without a known effective wavelength sorts last and
        # is kept in the table and the CSV but not plotted.
        self.assertEqual(info["rows2"], [SED_HEADER, OTHER_V_ROW,
                                         OTHER_XX_ROW])
        self.assertEqual(info["simbad2"], 1)
        self.assertEqual(info["plotted2"], 1)
        self.assertIn(OTHER_XX_CSV, info["csv2"])
        self.assertIn(OTHER_V_CSV, info["csv2"])
        self.assertNotIn("# Model:", info["csv2"])

    def test_sed_panel_repeat_served_from_cache(self):
        """A second lookup of the same name is served from the cache."""
        info = self._driver_result()
        self.assertEqual(info["simbadRepeat"], 1,
                         "repeat lookup of the same name issued a new fetch")
        self.assertEqual(info["plottedRepeat"], 8)

    def test_sed_canvas_resizable(self):
        """The canvas height tracks the width; a panel drag sets a manual one.

        The proportional height is half the canvas width, clamped to
        160-560 px, like the airmass plot's width-proportional
        height. The panel's bottom/corner drag adds its vertical
        delta to the canvas height (the manual height, mirroring
        the airmass plot's chartSizeH).
        """
        info = self._driver_result()
        self.assertEqual(info["sedH800"], "400px")
        self.assertEqual(info["sedH200"], "160px")
        self.assertEqual(info["sedH2000"], "560px")
        self.assertEqual(info["dragCh0"], 400)
        self.assertEqual(info["sedSizeH"], 480)
        self.assertEqual(info["sedStyleH"], "480px")

    def test_sed_bottom_edge_handle(self):
        """The strip under the SED plot drags the plot height, not the panel.

        Grabbing the #sed-edge strip sets a manual canvas height from
        the pointer delta, clamped to the proportional bounds (160-560
        px), live on every move; the drag ends on mouseup.
        """
        info = self._driver_result()
        self.assertIn(
            "#sed-edge { height: 6px; cursor: ns-resize; }", self.page)
        self.assertTrue(info["edgeHasHandler"],
                        "no mousedown handler on the #sed-edge strip")
        self.assertEqual(info["edgeKind"], "sed-edge")
        self.assertEqual(info["edgeH0"], 480)
        self.assertEqual(info["edgeSedSizeH"], 510)
        self.assertEqual(info["edgeStyleH"], "510px")
        self.assertIsNone(info["edgeDragAfter"],
                          "dragState still set after mouseup")
        self.assertEqual(info["edgeClampMin"], 160)
        self.assertEqual(info["edgeClampMax"], 560)

    def test_sed_point_hover_tooltip(self):
        """Hovering a plotted point shows its values; leaving hides them.

        The tooltip is created on first hover and anchored 12 px below
        the data point (not the cursor), listing the band, wavelength
        in micrometers, and the magnitude with its error when stated;
        for the Vega-calibrated bands it also lists both flux values.
        In the All targets (together) view the target's name prefixes
        the band.
        """
        info = self._driver_result()
        self.assertEqual(info["hoverPts"], 16)
        self.assertEqual(info["hoverShown"], "block")
        fu = FL["U"] * 10 ** (-0.4 * 0.03)
        flux = ("F\u03bb (W m\u207b\u00b2 \u00b5m\u207b\u00b9) = "
                + _js_exp(fu) + "\n"
                + "\u03bbF\u03bb (W m\u207b\u00b2) = "
                + _js_exp(fu * 0.3597) + "\n")
        self.assertEqual(
            info["hoverText"],
            "U\n\u03bb = 0.360 \u00b5m\nmag = 0.03\n"
            + flux + "ref = 2002yCat.2237....0D")
        self.assertEqual(info["hoverTopDelta"], 12)
        self.assertEqual(info["hoverMissShown"], "none")
        self.assertEqual(info["hoverAfterLeave"], "none")
        self.assertEqual(info["togetherHoverPts"], 49)
        self.assertEqual(
            info["togetherHoverText"],
            "Vega  U\n\u03bb = 0.360 \u00b5m\nmag = 0.03\n"
            + flux + "ref = 2002yCat.2237....0D")

    def test_sed_tooltip_all_units(self):
        """The hover lists every brightness unit a Vega band gives.

        For the Vega-calibrated bands (U, B, V, R, I, J, H, K) the
        tooltip adds both flux values, F_lambda and lambda F_lambda,
        in three-decimal exponential notation, in the magnitudes
        mode as in the flux modes, alongside the magnitude; other
        bands show no flux lines.
        """
        info = self._driver_result()
        fu = FL["U"] * 10 ** (-0.4 * 0.03)
        self.assertEqual(info["fluxHoverPts"], 16)
        self.assertEqual(
            info["fluxHoverText"],
            "U\n\u03bb = 0.360 \u00b5m\nmag = 0.03\n"
            "F\u03bb (W m\u207b\u00b2 \u00b5m\u207b\u00b9) = "
            + _js_exp(fu) + "\n"
            + "\u03bbF\u03bb (W m\u207b\u00b2) = "
            + _js_exp(fu * 0.3597) + "\n"
            + "ref = 2002yCat.2237....0D")

    def test_sed_model_mag_units(self):
        """The fitted model plots in the magnitude units, too.

        With the Model fit option on, a magnitude plot carries the
        model as faint diamonds at the target's plotted bands'
        model magnitudes (45% opacity, joined by a dashed
        connector the Lines option does not gate), recorded in
        __sedPts after the observed points (each flagged model,
        with the fit's key, family, Teff, log g, and N); the
        magnitude axis range extends over all eight of the model's
        synthetic magnitudes (not only the plotted bands'), so a
        cool model's faint blue magnitudes widen the plot; and the
        point hover lists the model's band, wavelength, model
        magnitude, both flux values (N times the model's per-band
        flux), and the fit it came from. The values are recomputed
        in Python from the embedded grid, independently of the
        page's arithmetic.
        """
        mags, n, meta = _red_model_fit()
        info = self._driver_result()
        self.assertIsNotNone(info["redModelPt"],
                             "no model point recorded in the "
                             "magnitude units")
        self.assertGreater(
            info["redRangeModel"]["gmax"],
            info["redRangePlain"]["gmax"],
            "the model's faint blue magnitudes do not extend the "
            "magnitude range")
        self.assertLessEqual(info["redRangeModel"]["gmin"],
                             info["redRangePlain"]["gmin"])
        self.assertEqual(info["redModelAlpha"], 1,
                         "the model plots at 45% opacity")
        self.assertEqual(info["redModelDash"], [2, 0],
                         "the model connector is dashed, "
                         "independent of the Lines option")
        self.assertEqual(info["redModelPts"], 3,
                         "one model point per plotted band")
        self.assertTrue(info["redFirstIsObserved"],
                        "the observed points precede the model's, "
                        "so the hover prefers them")
        pt = info["redModelPt"]
        self.assertEqual(pt["band"], "J")
        self.assertTrue(pt["model"])
        self.assertEqual(pt["modelKey"], meta["key"])
        self.assertEqual(pt["family"], meta["family"])
        self.assertEqual(pt["teffK"], meta["teff_k"])
        self.assertEqual(pt["logg"], meta["logg"])
        self.assertTrue(math.isclose(pt["N"], n, rel_tol=1e-9))
        self.assertAlmostEqual(pt["mag"], float(mags["J"]), places=3)
        tip = info["redModelTooltip"]
        self.assertTrue(tip.startswith("J (model)"))
        self.assertIn("\u03bb = 1.235 \u00b5m", tip)
        self.assertIn("F\u03bb (W m\u207b\u00b2 \u00b5m\u207b\u00b9) = ",
                      tip)
        self.assertIn("\u03bbF\u03bb (W m\u207b\u00b2) = ", tip)
        self.assertIn("model: %s %d K (log g %.1f), N = "
                      % (meta["family"], meta["teff_k"], meta["logg"]),
                      tip)

    def test_target_select_widths(self):
        """The target dropdowns size to their longest option.

        The finding-chart, observing-windows, and annual-calendar
        target dropdowns and the SED target dropdown (whose options
        include the All targets (separate) and All targets
        (together) labels) all get an explicit width from the
        longest option text, so long target names and the All
        targets labels are not cut off.
        """
        widths = self._driver_result()["selWidths"]
        self.assertIsNotNone(widths)
        for key in ("windows", "calendar", "finding", "sed"):
            self.assertEqual(widths[key], "272px")

    def test_sed_reference_column(self):
        """The table lists each band's reference; the tooltip shows it.

        A Simbad flux line's bibliography code (after the error
        brackets and the quality letter) is stored with the flux,
        listed in the table's Reference column (each cell of a named
        target's table links to that target's CDS Simbad name-search
        page, the word Simbad where the record lacks a reference,
        and a plain dash for a nameless target), and added to the
        point hover tooltip.
        """
        mags, n, chi2, meta, flux = _vega_model_mags()
        info = self._driver_result()
        self.assertEqual(info["rows"][0], SED_HEADER)
        self.assertEqual(info["rows"][6],
            _sed_row("J", "1.235", "-0.177", "0.206", mags, n, flux,
                     "2003yCat.2246....0C"))
        self.assertEqual(info["refCell"], {
            "text": "2002yCat.2237....0D",
            "href": "https://simbad.cfa.harvard.edu/simbad/"
                    "sim-basic?Ident=Vega",
            "target": "_blank"})
        self.assertEqual(info["rows2"][1], OTHER_V_ROW)
        self.assertEqual(info["refCell2"], {
            "text": "Simbad",
            "href": "https://simbad.cfa.harvard.edu/simbad/"
                    "sim-basic?Ident=Other",
            "target": "_blank"})
        self.assertEqual(info["stored"]["U"]["ref"],
                         "2002yCat.2237....0D")

    def test_sed_canvas_themed(self):
        """A theme switch refills the SED canvas with the theme colors.

        The first fill uses the new theme's background and the axis
        text uses its foreground, so the plot follows the page theme
        like the airmass plot.
        """
        info = self._driver_result()
        self.assertTrue(
            info["redBg"],
            "SED canvas not refilled with the red theme background")
        self.assertTrue(info["redFg"])
        self.assertTrue(info["redRect"])

    def test_sed_target_dropdown_options(self):
        """The SED dropdown offers each target, then All targets
        (separate) and (together)."""
        info = self._driver_result()
        self.assertEqual(info["optVals"],
                         ["0", "1", "2", "separate", "together"])
        self.assertEqual(info["optLabels"],
                         ["Vega", "Other", "Vega",
                          "All targets (separate)",
                          "All targets (together)"])

    def test_sed_all_targets_together(self):
        """The together choice plots every target on one canvas with a legend.

        The four targets carry 25 plotted bands (8 + 1 + 8 + 8); the
        legend names each target in order; the table area holds a
        section per target (9 + 3 + 9 + 9 table rows); and the
        photometry-less target (Sirius) is looked up exactly once and
        stored on the target. The sections of the three targets
        whose records state a spectral type carry the
        model-spectrum fit in their status; the 'Other' target
        (stored fluxes, no record, one U-K magnitude) carries the
        fit's one-line note in its status.
        """
        info = self._driver_result()
        self.assertTrue(info["togetherQuerying"],
                        "no querying status while Sirius' lookup is in flight")
        self.assertEqual(info["togetherStatus"], "")
        self.assertTrue(info["togetherChartShown"])
        self.assertEqual(info["togetherArcs"], 25)
        self.assertEqual(info["togetherLegend"],
                         ["Vega", "Other", "Vega", "Sirius"])
        secs = info["togetherSections"]
        self.assertEqual([s["name"] for s in secs],
                         ["Vega", "Other", "Vega", "Sirius"])
        self.assertEqual([s["rows"] for s in secs], [9, 3, 9, 9])
        self.assertEqual(secs[1]["status"],
                         "Only one U\u2013K magnitude; need at "
                         "least two for a fit.")
        self.assertTrue(all("Model spectrum" in secs[i]["status"]
                            for i in (0, 2, 3)))
        self.assertFalse(any(s["canvas"] for s in secs))
        self.assertEqual(info["togetherSimbad"], 2)
        self.assertEqual(info["siriusStored"], info["stored"])

    def test_sed_model_fit_checkbox(self):
        """The Model fit checkbox toggles the model-spectrum curve.

        It is checked by default (state.options.sedModel true); in
        the flux units the fitted curve (the 45% opacity stroke)
        draws while the option is on and is absent once the checkbox
        is unchecked, and the change handler updates
        state.options.sedModel.
        """
        info = self._driver_result()
        self.assertTrue(info["modelChkDefault"])
        self.assertTrue(info["sedModelDefault"])
        self.assertFalse(info["sedModelAfterToggle"])
        self.assertTrue(info["sedModelAfterRevert"])
        self.assertEqual(info["modelCurveFluxOn"], 1)
        self.assertEqual(info["modelCurveFluxOff"], 0)

    def test_sed_fit_status_per_target(self):
        """Every target with photometry says how it got no fit.

        The single-target view and each All targets section of a
        target with photometry but fewer than two usable U-K
        magnitudes carry the fit's one-line note in its status; a
        record with a spectral type (G2V) still fits from its
        photometry.
        """
        info = self._driver_result()
        self.assertEqual(info["noSpecNote"],
                         "Only one U\u2013K magnitude; need at "
                         "least two for a fit.")
        self.assertEqual(info["decSpecFit"], "ok")
        for secs in (info["togetherSections"], info["sepSections"]):
            self.assertEqual(secs[1]["status"],
                             "Only one U\u2013K magnitude; need at "
                             "least two for a fit.")
            self.assertTrue(all("Model spectrum" in secs[i]["status"]
                                for i in (0, 2, 3)))

    def test_sed_all_targets_separate(self):
        """The separate choice gives each target its own canvas and table.

        The main chart is hidden; each of the four targets gets a
        section with a canvas (the proportional 450 px height for
        the stub's connected 900 px width, with no manual height
        set) and a table (9 + 3 + 9 + 9 rows), and the
        total plotted bands across the sections is 25. The sections
        of the three targets whose records state a spectral type
        carry the model-spectrum fit in their status; the 'Other'
        target (stored fluxes, no record, one U-K magnitude)
        carries the fit's one-line note in its status.
        """
        info = self._driver_result()
        self.assertTrue(info["sepChartHidden"])
        secs = info["sepSections"]
        self.assertEqual([s["name"] for s in secs],
                         ["Vega", "Other", "Vega", "Sirius"])
        self.assertTrue(all(s["canvas"] for s in secs))
        self.assertTrue(all(s["canvasH"] == "450px" for s in secs))
        self.assertEqual([s["rows"] for s in secs], [9, 3, 9, 9])
        self.assertEqual(secs[1]["status"],
                         "Only one U\u2013K magnitude; need at "
                         "least two for a fit.")
        self.assertTrue(all("Model spectrum" in secs[i]["status"]
                            for i in (0, 2, 3)))
        self.assertEqual(info["sepArcs"], 25)

    def test_sed_separate_canvas_sized_from_dom(self):
        """Each per-target canvas sizes from the panel's width.

        The separate sections are appended to the panel before
        their canvases draw, so each canvas reads the panel's
        width (900 px in the stub, once connected) and takes the
        proportional height (450 px, the min of the 560 px cap and
        half the width) with the stub's device-pixel-ratio backing
        store (1800 px wide).
        """
        info = self._driver_result()
        self.assertEqual([s["canvasH"] for s in info["sepSections"]],
                         ["450px"] * 4)
        self.assertEqual(info["sepCanvasW"], [1800] * 4)

    def test_sed_all_targets_csv(self):
        """The CSV export in the sentinel choice concatenates one block
        per target with photometry into sed-all.csv."""
        mags, n, chi2, meta, flux = _vega_model_mags()
        info = self._driver_result()
        self.assertEqual(info["allCsvName"], "sed-all.csv")
        for token in (
            "# Target: Vega",
            "# Target: Other",
            "# Target: Sirius",
            CSV_HEADER,
            _sed_csv_row("U", "0.3597", "0.03", "", mags, n, flux),
            OTHER_XX_CSV,
            _sed_csv_row("J", "1.235", "-0.177", "0.206", mags, n, flux),
        ):
            self.assertIn(token, info["allCsv"])
        self.assertEqual(info["allCsv"].count("# Target: Vega"), 2)
        self.assertEqual(
            info["allCsv"].count(
                "# Model (Teff, log g fitted): %s %d K"
                % (meta["family"], meta["teff_k"])), 3,
            "the # Model: line appears once per target with a fit "
            "(Vega, the cached Vega, and Sirius stubbed to Vega's "
            "record)")
        self.assertIn("\n\n# Target: Other", info["allCsv"])

    def test_sed_axis_padding(self):
        """The SED axes give the data 20% headroom on each side.

        The wavelength (log) range runs from 0.8x to 1.2x of the
        plotted bands' wavelengths, and the magnitude range is
        widened by a fifth of its span on each side (the span is
        first widened to 0.5 mag when it is narrower, so a single
        point still has room).
        """
        info = self._driver_result()
        self.assertAlmostEqual(info["rangeUmin"], 0.3597 * 0.8, places=9)
        self.assertAlmostEqual(info["rangeUmax"], 2.159 * 1.2, places=9)
        self.assertAlmostEqual(info["rangeGmin"], -0.177 - 0.2 * 0.5,
                               places=9)
        self.assertAlmostEqual(info["rangeGmax"], 0.129 + 0.2 * 0.5,
                               places=9)

    def test_sed_connector_lines(self):
        """Dashed lines connect the plotted points; the panel
        checkbox toggles them.

        With Vega's 8 plotted bands the connector adds one line
        segment per additional point (7 lineTo calls) and a
        setLineDash on/off pair; with the option off, no dash
        pattern is set and no connector segments are drawn. The
        checkbox defaults to on, and its change handler updates the
        stored option.
        """
        info = self._driver_result()
        self.assertTrue(info["linesChkDefault"])
        self.assertTrue(info["sedLinesDefault"])
        self.assertEqual(info["lineDashOn"], [2, 0])
        self.assertEqual(info["lineToOn"] - info["lineToOff"], 7)
        self.assertEqual(info["dashOnOff"], 0)
        self.assertFalse(info["sedLinesAfterToggle"])
        self.assertTrue(info["sedLinesAfterRevert"])

    def test_sed_connector_lines_multi(self):
        """In the together choice each series draws its own connector.

        The four targets plot 8, 1, 8 and 8 bands, so the connectors
        add 7 + 0 + 7 + 7 = 21 line segments compared with the
        lines-off draw of the same chart.
        """
        info = self._driver_result()
        self.assertEqual(info["togetherLineOn"] - info["togetherLineOff"],
                         21)

    def test_sed_units_selector(self):
        """The Units dropdown offers magnitudes, F_lambda and
        lambda F_lambda, defaults to magnitudes, and the option
        round-trips through normalizeState and the change handler."""
        info = self._driver_result()
        self.assertEqual(info["unitsOpts"], [
            ["mag", "Magnitudes"],
            ["flux", "F\u03bb (W m\u207b\u00b2 \u00b5m\u207b\u00b9)"],
            ["fluxlam", "\u03bbF\u03bb (W m\u207b\u00b2)"]])
        self.assertEqual(info["unitsDefault"], "mag")
        self.assertEqual(info["nsUnitsJunk"], "mag")
        self.assertEqual(info["nsUnitsFlux"], "flux")
        self.assertEqual(info["unitsAfterToggle"], "fluxlam")
        self.assertEqual(info["unitsAfterRevert"], "mag")

    def test_sed_flux_zero_points(self):
        """The Vega zero points match the sourced per-band values.

        U-I: Bessell & Murphy 2011's AB_nu offsets applied to the
        AB anchor 3631 Jy with V(Vega) = 0.03, at the Table 5
        pivots; J-H-K: the synthetic-Vega 2MASS zero points (Cohen,
        Wheaton & Megeath 2003, Table 2); both read 2026-11-28.
        F_lambda,0 = F_nu,0 c / lambda_p^2; a band with no Vega
        zero point (F606W, F814W) returns null.
        """
        info = self._driver_result()
        self.assertIsNone(info["zpF606W"])
        self.assertIsNone(info["zpF814W"])
        self.assertAlmostEqual(info["zpU"], FL["U"],
                               delta=FL["U"] * 1e-9)
        self.assertAlmostEqual(info["zpV"], FL["V"],
                               delta=FL["V"] * 1e-9)
        self.assertAlmostEqual(info["zpJ"], FL["J"],
                               delta=FL["J"] * 1e-9)
        self.assertAlmostEqual(info["zpK"], FL["K"],
                               delta=FL["K"] * 1e-9)

    def test_sed_flux_values(self):
        """Flux unit values and the 0.8x/1.2x flux range headroom.

        The plotted flux is the band's Vega zero point scaled by
        10^(-0.4 * magnitude) (lambda F_lambda multiplied by the
        effective wavelength); the range over Vega's eight
        Vega-calibrated bands gives the plotted fluxes 0.8x to
        1.2x headroom, and a band set without a Vega-calibrated
        band (W1, F606W) gives a null range.
        """
        info = self._driver_result()
        fv = FL["V"] * 10 ** (-0.4 * 8.0)
        self.assertAlmostEqual(info["yvalFlux"], fv, delta=fv * 1e-9)
        self.assertAlmostEqual(info["yvalFluxLam"], fv * 0.5488,
                               delta=fv * 1e-9)
        self.assertIsNone(info["rangeFluxNull"])
        mags = {"U": 0.03, "B": 0.03, "V": 0.03, "R": 0.07, "I": 0.10,
                "J": -0.177, "H": -0.029, "K": 0.129}
        ff = [FL[b] * 10 ** (-0.4 * m) for b, m in mags.items()]
        self.assertAlmostEqual(info["fluxRange"]["gmin"],
                               min(ff) * 0.8, places=9)
        self.assertAlmostEqual(info["fluxRange"]["gmax"],
                               max(ff) * 1.2, places=9)

    def test_sed_flux_plot(self):
        """Flux mode plots only the Vega-calibrated bands, log axis.

        The archived Vega record has all eight
        Vega-calibrated bands, so in flux mode it plots eight
        points with the flux axis title; the status carries the
        model-spectrum fit without the flux-units note. A record
        whose bands all lack a Vega zero point
        (FluxT, F606W/F814W) plots nothing, the canvas shows an
        explanatory note, the line at the panel's bottom names the
        Vega-calibrated bands, and the status line carries the
        no-usable-photometry model note.
        """
        mags, n, chi2, meta, flux = _vega_model_mags()
        info = self._driver_result()
        self.assertEqual(info["vegaFluxPlotted"], 8)
        self.assertIn(
            "Model spectrum (Teff, log g fitted): %s %d K "
            "(log g %.1f, [Fe/H] 0.0)"
            % (meta["family"], meta["teff_k"], meta["logg"]),
            info["vegaFluxStatus"])
        self.assertNotIn("The model curve plots in the flux units.",
                         info["vegaFluxStatus"])
        self.assertTrue(any("F\u03bb (W m\u207b\u00b2 \u00b5m\u207b\u00b9)"
                            in n for n in info["vegaFluxNote"]))
        self.assertEqual(info["fluxPlotted"], 0)
        self.assertEqual(info["fluxStatus"],
            "No U\u2013K photometry; no fit.")
        self.assertEqual(info["fluxUnitsNote"],
            "No Vega-calibrated bands (U, B, V, R, I, J, H, K) to "
            "plot; the bands stay in the table and the CSV export.")
        self.assertEqual(info["fluxLabels"],
            ["No Vega-calibrated bands (U, B, V, R, I, J, H, K) "
             "to plot"])

    def test_sed_separate_section_controls(self):
        """The separate view gives each target its own plot controls.

        Each per-target section carries a controls row with a Lines
        and a Model fit checkbox, and a drag strip under its canvas
        whose mousedown starts that section's resize.
        """
        info = self._driver_result()
        self.assertEqual(info["sepNSec"], 5)
        self.assertTrue(all(info["sepHasChks"]),
                        "every section carries its two checkboxes")
        self.assertTrue(all(info["sepEdgeHas"]),
                        "every section's canvas has a drag strip")

    def test_sed_separate_per_section_opts(self):
        """Each section's checkboxes drive only its own plot.

        Toggling a section's Model fit checkbox turns its model
        curve off for that section (no 0.45-opacity stroke in the
        flux units) and stores the choice on the section (so an
        untouched section keeps following the global option); the
        Lines checkbox likewise gates its own dashed connector.
        """
        info = self._driver_result()
        self.assertGreaterEqual(info["sepModelOn"], 1,
                                "section 0's model curve plots on")
        self.assertFalse(info["sepModelOpt0"],
                         "toggling the section's checkbox stores false")
        self.assertEqual(info["sepModelOff"], 0,
                         "section 0's model curve is gone")
        self.assertTrue(info["sepModelOpt0Revert"])
        self.assertFalse(info["sepLinesOpt0"])
        self.assertEqual(info["sepLinesOff"], 2,
                         "only the model's dashed connector, the "
                         "observed one off")
        self.assertTrue(info["sepLinesOpt0Revert"])
        self.assertEqual(info["sepLinesOn"], 4,
                         "the model's and the observed connector's "
                         "setLineDash on/off pairs when the option "
                         "is on")

    def test_sed_separate_edge_drag(self):
        """Dragging a section's strip sets that section's height.

        The strip under a per-target canvas starts a sed-sep-edge
        drag carrying the section's index and the canvas's current
        height; moving the pointer sets that section's manual height
        (clamped to the plot bounds) and re-lays its canvas.
        """
        info = self._driver_result()
        self.assertEqual(info["sepEdgeKind"], "sed-sep-edge")
        self.assertEqual(info["sepEdgeIdx"], 0)
        self.assertEqual(info["sepEdgeH0"], 450)
        self.assertEqual(info["sepEdgeClientH0"], 450)
        self.assertEqual(info["sepEdgeOptH"], 550)
        self.assertEqual(info["sepEdgeStyleH"], "550px")
        self.assertEqual(info["sepEdgeClampMax"], 560)
        self.assertEqual(info["sepEdgeClampMin"], 160)
        self.assertIsNone(info["sepEdgeDragAfter"])

    def test_sed_model_magnitudes_table_and_csv(self):
        """The table and CSV carry the fitted model's synthetic mags.

        With a usable fit, each U-K band row lists the model
        magnitude (the fit scaling N times the model's per-band flux
        over the band's Vega zero point) after the magnitude; the
        CSV carries the same values in its model_magnitude column
        plus a # Model: header line naming the model, its
        chi^2/dof, the bands used, and N; and a target without a
        fit shows dashes in the table, empty cells in the CSV, and
        no # Model: line. Each row also lists the record's and the
        model's F_lambda and lambda F_lambda (Vega-system fluxes,
        three-significant-figure scientific); without a fit the
        model cells are dashes in the table and empty in the CSV.
        The expected values are recomputed in Python from the
        embedded grid and the fixture, independently of the page's
        arithmetic.
        """
        mags, n, chi2, meta, flux = _vega_model_mags()
        info = self._driver_result()
        self.assertIn(
            "# Model (Teff, log g fitted): %s %d K (log g %.1f, "
            "[Fe/H] 0.0); \u03c7\u00b2/dof %.2f/2 over J, H, K; "
            "N = (R/d)\u00b2 = %s"
            % (meta["family"], meta["teff_k"], meta["logg"],
               chi2 / 2.0, _js_exp(n)), info["csv"])
        for row in (_sed_csv_row("U", "0.3597", "0.03", "",
                                 mags, n, flux),
                    _sed_csv_row("J", "1.235", "-0.177", "0.206",
                                 mags, n, flux),
                    _sed_csv_row("H", "1.662", "-0.029", "0.146",
                                 mags, n, flux),
                    _sed_csv_row("K", "2.159", "0.129", "0.186",
                                 mags, n, flux)):
            self.assertIn(row, info["csv"])
        self.assertEqual(info["rows"][1],
            _sed_row("U", "0.3597", "0.03", "-", mags, n, flux,
                     "2002yCat.2237....0D"))
        self.assertEqual(info["rows"][6],
            _sed_row("J", "1.235", "-0.177", "0.206", mags, n, flux,
                     "2003yCat.2246....0C"))
        self.assertEqual(info["rows2"][1], OTHER_V_ROW)
        self.assertEqual(info["rows2"][2], OTHER_XX_ROW)
        self.assertNotIn("# Model:", info["csv2"])
