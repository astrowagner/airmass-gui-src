"""Unit tests for the airmass math (astro.py) and the chart figure layout.

Dates are fixed to Phoenix on 2026-11-20 so the assertions are stable;
numeric checks compare against astropy where astro.py claims agreement.
"""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.time import Time

from airmass_gui.astro import (
    altitude_from_airmass,
    airmass_from_altitude,
    airmass_series,
    format_dec_dms,
    format_ra_hours,
    horizon_airmass,
    parse_dec,
    parse_ra,
    sky_coord_from_entries,
    sun_shading_intervals,
)
from airmass_gui.chart import AIRMASS_TICKS, ALT_TICKS, render_figure
from airmass_gui.observatories import PRESETS
from airmass_gui.workspace import new_workspace

LBT = PRESETS["Mount Graham (LBT)"]
VEGA = SkyCoord("18h36m56.30142s", "+38d47m01.4506s", frame="icrs")
PHOENIX = ZoneInfo("America/Phoenix")


def start_end(days=1.0):
    """Return a fixed Phoenix-noon start (2026-11-20) and an end days later."""
    start = Time(datetime(2026, 11, 20, 12, 0, tzinfo=PHOENIX), format="datetime")
    return start, start + days * u.day


def to_local(mjd, tz):
    """Convert an MJD to a wall-clock datetime in tz."""
    return Time(mjd, format="mjd").datetime.replace(tzinfo=__import__("datetime").timezone.utc).astimezone(tz)


class AirmassFormulaTest(unittest.TestCase):
    """Kasten & Young airmass and its inverse against known values."""
    def test_zenith(self):
        """X(90 deg) is exactly 1.0."""
        self.assertAlmostEqual(float(airmass_from_altitude(np.array([90.0]))[0]), 1.0, places=3)

    def test_30_deg_altitude(self):
        """X(30 deg) is 1.9949 (Kasten & Young 1989, normalized)."""
        x = float(airmass_from_altitude(np.array([30.0]))[0])
        self.assertAlmostEqual(x, 1.9949, places=4)

    def test_below_horizon(self):
        """Below the horizon the airmass is inf."""
        self.assertTrue(np.isinf(airmass_from_altitude(np.array([-0.5]))[0]))

    def test_horizon_airmass(self):
        """The horizon airmass is 37.93."""
        self.assertAlmostEqual(horizon_airmass(), 37.93, places=2)

    def test_inverse_zenith(self):
        """altitude_from_airmass(1) is exactly 90 deg."""
        self.assertEqual(float(altitude_from_airmass(np.array([1.0]))[0]), 90.0)

    def test_inverse_horizon(self):
        """Inverting the horizon airmass returns 0 deg."""
        self.assertAlmostEqual(float(altitude_from_airmass(np.array([horizon_airmass()]))[0]), 0.0, places=6)

    def test_inverse_known(self):
        """altitude_from_airmass(2) is 29.9145 deg."""
        self.assertAlmostEqual(float(altitude_from_airmass(np.array([2.0]))[0]), 29.9145, places=4)

    def test_inverse_roundtrip(self):
        """Round-trip X -> alt -> X agrees to 1e-6 deg from 1 to 89 deg."""
        alts = np.array([1.0, 5.0, 15.0, 30.0, 45.0, 60.0, 75.0, 89.0])
        back = altitude_from_airmass(airmass_from_altitude(alts))
        self.assertLess(float(np.max(np.abs(back - alts))), 1e-6)

    def test_inverse_clipping(self):
        """Out-of-range airmass clips to [0, 90] deg."""
        self.assertAlmostEqual(float(altitude_from_airmass(np.array([99.0]))[0]), 0.0, places=6)
        self.assertEqual(float(altitude_from_airmass(np.array([0.5]))[0]), 90.0)


class VegaAtLBTTest(unittest.TestCase):
    """Vega's airmass curve over one day at LBT."""
    def test_transit_airmass(self):
        """Vega is up at LBT and reaches X < 1.01."""
        start, end = start_end()
        _times, alt, x = airmass_series(LBT, VEGA, start, end)
        finite = np.isfinite(x)
        self.assertTrue(finite.any(), "Vega should be above the horizon at LBT")
        self.assertLess(float(x[finite].min()), 1.01)
        self.assertGreater(float(alt[finite].max()), 83.0)

    def test_one_rise_one_set(self):
        """Exactly one rise and one set over the day."""
        start, end = start_end()
        _times, alt, _x = airmass_series(LBT, VEGA, start, end)
        up = alt > 0.0
        self.assertEqual(int(np.sum(up[1:] & ~up[:-1])), 1)
        self.assertEqual(int(np.sum(~up[1:] & up[:-1])), 1)


class SunEventsTest(unittest.TestCase):
    """Sun shading intervals (day/night) at LBT for 2026-11-20."""
    def test_night_window(self):
        """One night: sunset 15.5-19.5 h, sunrise 4.5-9.5 h local time."""
        start, end = start_end()
        intervals = sun_shading_intervals(LBT, start, end)
        kinds = [kind for _a, _b, kind in intervals]
        self.assertIn("day", kinds)
        self.assertIn("night", kinds)
        night = [(a, b) for a, b, kind in intervals if kind == "night"]
        self.assertEqual(len(night), 1)
        t_start = to_local(night[0][0], PHOENIX)
        t_end = to_local(night[0][1], PHOENIX)
        self.assertEqual(t_start.date(), datetime(2026, 11, 20).date())
        self.assertGreater(t_start.hour + t_start.minute / 60.0, 15.5)
        self.assertLess(t_start.hour + t_start.minute / 60.0, 19.5)
        self.assertGreater(t_end.hour, 4.5)
        self.assertLess(t_end.hour, 9.5)


class ParseTest(unittest.TestCase):
    """RA and Dec string parsing."""
    def test_ra_hms(self):
        """Colons: 18:36:56.30142 -> hours."""
        self.assertAlmostEqual(parse_ra("18:36:56.30142"), 18 + 36 / 60 + 56.30142 / 3600, places=9)

    def test_ra_suffixes(self):
        """h/m/s suffixes parse the same."""
        self.assertAlmostEqual(parse_ra("18h36m56.3s"), 18 + 36 / 60 + 56.3 / 3600, places=6)

    def test_ra_decimal_hours(self):
        """Decimal hours pass through unchanged."""
        self.assertAlmostEqual(parse_ra("18.615638"), 18.615638, places=9)

    def test_ra_decimal_degrees(self):
        """Values >= 24 are degrees, divided by 15."""
        self.assertAlmostEqual(parse_ra("279.23458"), 279.23458 / 15, places=6)

    def test_dec_dms(self):
        """Signed DMS dec, including negative."""
        self.assertAlmostEqual(parse_dec("+38:47:01.45"), 38 + 47 / 60 + 1.45 / 3600, places=9)
        self.assertAlmostEqual(parse_dec("-30:14:42"), -(30 + 14 / 60 + 42 / 3600), places=9)

    def test_dec_decimal(self):
        """Decimal degrees pass through unchanged."""
        self.assertAlmostEqual(parse_dec("38.78374"), 38.78374, places=9)

    def test_dec_negative_zero_degree(self):
        """The sign of a sexagesimal dec comes from the text, not the number.

        Entries between 0 and -1 deg have a degree part of -0, which
        "deg < 0" reads as positive; the leading "-" must sign the
        entry (Simbad prints delta Ori as -00 17 56.74).
        """
        self.assertAlmostEqual(parse_dec("-00:17:57"), -(17 / 60 + 57 / 3600), places=9)
        self.assertAlmostEqual(parse_dec("-00:30:00"), -0.5, places=9)
        self.assertAlmostEqual(parse_dec("-0:00:48"), -48 / 3600, places=9)
        self.assertAlmostEqual(parse_dec("-00d30m00s"), -0.5, places=9)
        self.assertAlmostEqual(parse_dec("+00:30:00"), 0.5, places=9)
        self.assertAlmostEqual(parse_dec("-01:00:00"), -1.0, places=9)
        self.assertAlmostEqual(parse_dec("-0.5"), -0.5, places=9)

    def test_dec_round_trip(self):
        """format_dec_dms then parse_dec round-trips small negative decs.

        A Simbad lookup formats the record's dec with format_dec_dms
        into the target field, which parse_dec reads back on add; decs
        between 0 and -1 deg must keep their sign.
        """
        for dec in (-0.2990944, -0.5, -0.0125, -1.0):
            self.assertAlmostEqual(parse_dec(format_dec_dms(dec)), dec, places=5)

    def test_ra_space_separated(self):
        """Two or three space-separated numbers are sexagesimal.

        Simbad prints coordinates space-separated (18 36 56.3); a
        single number keeps its present meaning (hours for RA, with
        values > 24 read as degrees).
        """
        self.assertAlmostEqual(parse_ra("18 36 56.3"), 18 + 36 / 60 + 56.3 / 3600, places=9)
        self.assertAlmostEqual(parse_ra("5 55 40.8"), 5 + 55 / 60 + 40.8 / 3600, places=9)
        self.assertAlmostEqual(parse_ra("7.5"), 7.5, places=9)
        self.assertAlmostEqual(parse_ra("279.2346"), 279.2346 / 15.0, places=9)
        with self.assertRaises(ValueError):
            parse_ra("1 2 3 4")

    def test_dec_space_separated(self):
        """Two or three space-separated numbers are sexagesimal decs.

        A leading "-" signs the whole entry, including entries whose
        degree part is 0 (Simbad prints delta Ori as -00 17 56.74).
        """
        self.assertAlmostEqual(parse_dec("-00 17 57"), -(17 / 60 + 57 / 3600), places=9)
        self.assertAlmostEqual(parse_dec("+38 47 01.28"), 38 + 47 / 60 + 1.28 / 3600, places=9)
        self.assertAlmostEqual(parse_dec("45"), 45.0, places=9)
        with self.assertRaises(ValueError):
            parse_dec("1 2 3 4")

    def test_invalid(self):
        """Garbage RA/Dec raises ValueError."""
        with self.assertRaises(ValueError):
            parse_ra("99:99:99")
        with self.assertRaises(ValueError):
            parse_dec("120")
        with self.assertRaises(ValueError):
            sky_coord_from_entries("not a ra", "not a dec")


class FormatTest(unittest.TestCase):
    """RA and Dec string formatting."""
    def test_ra_format(self):
        """279.234583 deg -> '18:36:56.30'."""
        self.assertEqual(format_ra_hours(279.234583), "18:36:56.30")

    def test_dec_format(self):
        """Signed DMS with 2-decimal seconds."""
        self.assertEqual(format_dec_dms(38 + 47 / 60 + 1.45 / 3600), "+38:47:01.45")
        self.assertEqual(format_dec_dms(-30.244), "-30:14:38.40")

    def test_format_seconds_carry(self):
        """Seconds round to hundredths first, then carry into minutes.

        Rounding a seconds field up to 60 must carry into the minutes,
        which can carry into the degrees or the day, instead of
        printing a negative seconds field.
        """
        def hours(h, m, s):
            return (h + m / 60.0 + s / 3600.0) * 15.0

        def deg(d, m, s):
            return d + m / 60.0 + s / 3600.0

        self.assertEqual(format_ra_hours(hours(18, 36, 59.97)), "18:36:59.97")
        self.assertEqual(format_dec_dms(deg(38, 47, 59.97)), "+38:47:59.97")
        self.assertEqual(format_ra_hours(hours(18, 36, 59.996)), "18:37:00.00")
        self.assertEqual(format_dec_dms(deg(38, 59, 59.996)), "+39:00:00.00")
        self.assertEqual(format_ra_hours(hours(23, 59, 59.996)), "00:00:00.00")
        self.assertEqual(format_dec_dms(-deg(0, 17, 56.74)), "-00:17:56.74")


class FigureTest(unittest.TestCase):
    """render_figure layout: dual axes, tick agreement, label extents."""
    @classmethod
    def setUpClass(cls):
        import matplotlib

        matplotlib.use("Agg")

    def test_render_default_workspace(self):
        """Renders the default workspace to a PNG > 5 kB."""
        data = new_workspace()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "chart.png"
            fig = render_figure(data, out)
            self.assertIsNotNone(fig)
            self.assertTrue(out.exists())
            self.assertGreater(out.stat().st_size, 5000)

    def test_figure_not_leaked_to_pyplot(self):
        """render_figure registers no figure with pyplot.

        The desktop app calls render_figure on every redraw; figures
        made with pyplot stay registered and pile up (25 after 25
        redraws). A standalone Figure keeps pyplot's list empty.
        """
        import matplotlib.pyplot as plt

        plt.close("all")
        data = new_workspace()
        for _ in range(25):
            render_figure(data)
        self.assertEqual(plt.get_fignums(), [])

    def test_axes_layout(self):
        """Airmass axis inverted at true altitudes, altitude axis 0-90 deg, both axes agreeing; labels have non-zero extents."""
        data = new_workspace()
        fig = render_figure(data)
        self.assertEqual(len(fig.axes), 2)
        ax, alt_ax = fig.axes[0], fig.axes[1]
        # Altitude defines the vertical axis: 0 deg at the bottom, 90 deg at the top.
        self.assertEqual(ax.get_ylim(), (0.0, 90.0))
        self.assertEqual(alt_ax.get_ylim(), (0.0, 90.0))
        # Left axis: airmass ticks at their true (nonlinear) altitudes, inverted
        # (X = 1 at the top, largest X near the horizon).
        expected = altitude_from_airmass(np.array(AIRMASS_TICKS))
        ticks = ax.get_yticks()
        self.assertAlmostEqual(float(max(ticks)), 90.0, places=9)
        self.assertLess(float(min(ticks)), 5.0)
        labels = [lab.get_text() for lab in ax.get_yticklabels()]
        self.assertEqual(len(ticks), len(AIRMASS_TICKS))
        for tick, label in zip(ticks, labels):
            idx = int(np.argmin(np.abs(expected - tick)))
            self.assertLess(abs(tick - expected[idx]), 1e-9)
            self.assertEqual(label, f"{AIRMASS_TICKS[idx]:g}")
        # Right axis: plain altitude scale 0-90 deg.
        self.assertTrue(np.allclose(alt_ax.get_yticks(), ALT_TICKS))
        self.assertEqual([lab.get_text() for lab in alt_ax.get_yticklabels()],
                         [f"{int(t)}\u00b0" for t in ALT_TICKS])
        # Both axes must agree: the X = 2 tick pixel reads as its true altitude.
        # render_figure builds a standalone Figure with no backend canvas, so
        # the test attaches an Agg canvas for pixel measurement only.
        import matplotlib.backends.backend_agg as backend_agg

        renderer = backend_agg.FigureCanvasAgg(fig).get_renderer()
        x2_alt = float(altitude_from_airmass(np.array([2.0]))[0])
        px = ax.transData.transform((0, x2_alt))[1]
        self.assertAlmostEqual(alt_ax.transData.inverted().transform((0, px))[1], x2_alt, places=4)
        for lab in ax.get_yticklabels() + alt_ax.get_yticklabels():
            ext = lab.get_window_extent(renderer=renderer)
            self.assertGreater(ext.width, 0)
            self.assertGreater(ext.height, 0)


class TestWarmupAstro(unittest.TestCase):
    """warmup_astro makes the first chart draw in a fresh interpreter fast.

    The first ICRS-to-horizon transform in a fresh interpreter
    downloads the IERS polar-motion bulletin (astropy re-fetches the
    predictive table once per process); warmup_astro does that fetch
    and builds the matplotlib font cache, so the first render_figure
    reads warm caches instead.
    """

    def test_first_transform_after_warmup_downloads_nothing(self):
        """A horizon transform after warmup_astro triggers no download.

        The IERS table is reset first so the first use needs the
        fetch, as in a fresh interpreter; whether the fetch happens
        inside warmup_astro or the bundled table already covers the
        current date, nothing may be downloaded during the later
        transform.
        """
        import astropy.utils.iers.iers as iers_mod
        from unittest import mock

        from astropy.coordinates import AltAz, EarthLocation, SkyCoord
        from astropy.time import Time
        from astropy.utils.iers import IERS_Auto

        from airmass_gui.astro import warmup_astro

        calls = []
        real = iers_mod.download_file

        def spy(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        IERS_Auto.iers_table = None
        with mock.patch.object(iers_mod, "download_file", spy):
            warmup_astro()
            fetched = len(calls)
            SkyCoord(10.0, 20.0, unit="deg", frame="icrs").transform_to(
                AltAz(obstime=Time.now(),
                      location=EarthLocation(lat=32.7 * u.deg,
                                              lon=-111.1 * u.deg,
                                              height=2400.0 * u.m)))
        self.assertEqual(len(calls), fetched)

    def test_first_render_fast_after_warmup(self):
        """A fresh subprocess renders in under 3 s once warmup_astro ran.

        Without the warmup the first render downloads the IERS
        polar-motion bulletin and takes about 14 s on this machine.
        """
        import subprocess
        import sys

        code = (
            "import time\n"
            "from airmass_gui.astro import warmup_astro\n"
            "from airmass_gui.chart import render_figure\n"
            "from airmass_gui.workspace import new_workspace\n"
            "warmup_astro()\n"
            "t0 = time.monotonic()\n"
            "render_figure(new_workspace())\n"
            "print(repr(time.monotonic() - t0))\n"
        )
        proc = subprocess.run([sys.executable, "-c", code],
                              capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        dt = float(proc.stdout.strip().splitlines()[-1])
        self.assertLess(dt, 3.0)
