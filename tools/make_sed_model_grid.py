"""Build the SED model-spectrum grid from BT-Settl/BT-NextGen VOTables.

Reads the [Fe/H] = 0.0, alpha = 0.0 model spectra for the 46
effective temperatures the page supports (2300-10000 K) at log g
4.0, 4.5, and 5.0 (and log g 5.5, which the mirror carries only to
5000 K) from SVO Theoretical Data Access Service VOTable files
(fetched from the hover2pi/btsettl GitHub mirror, read 2026-11-28;
the mirror provides no metallicity slices, so [Fe/H] stays 0.0),
interpolates each onto the page's eight photometric pivot
wavelengths and onto a fixed 41-point curve grid, and writes
``src/airmass_gui/sed_model_grid.json`` (the grid the page fetches
beside it on first use of the SED panel),
``tests/fixtures/sed_models_manifest.txt`` (the SHA-256 of every
source file with its URL and date), and a byte copy of one source
file (the 10000 K log g 4.5 model) as a test fixture.

Usage:
    python tools/make_sed_model_grid.py [--src DIR]

The pivot wavelengths are parsed out of ``src/airmass_gui/site.py``
(the SED_VEGA_ZEROPOINTS block), so the grid always matches the page's
bands. Fluxes are converted from erg cm^-2 s^-1 A^-1 (per unit stellar
surface area) to W m^-2 um^-1 by a factor of 10.
"""

import argparse
import hashlib
import json
import re
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SITE_PY = REPO_ROOT / "src" / "airmass_gui" / "site.py"
GRID_PATH = REPO_ROOT / "src" / "airmass_gui" / "sed_model_grid.json"
MANIFEST_PATH = REPO_ROOT / "tests" / "fixtures" / "sed_models_manifest.txt"
FIXTURE_XML = REPO_ROOT / "tests" / "fixtures" / "btsettl_lte100_4p5.xml"

RETRIEVED = "2026-11-28"
MIRROR_HOST = "https://raw.githubusercontent.com/hover2pi/btsettl/master/"

# The 46 effective temperatures (K) the page's SED model fit supports.
# lteNNN files: NNN = Teff/100.
TEFFS = [2300, 2500, 2700, 2800, 3000, 3100, 3200, 3400, 3500, 3700,
         3900, 4100, 4200, 4400, 4500, 4600, 4700, 4800, 5000, 5100,
         5300, 5400, 5500, 5600, 5700, 5800, 5900, 6000, 6100, 6300,
         6400, 6600, 6700, 6900, 7000, 7200, 7600, 7800, 8200, 8400,
         8600, 8800, 9000, 9400, 9600, 10000]

# The log g slices the page's grid search fits over, as file names.
# The mirror carries log g 5.5 only to 5000 K.
LOGGS = [("4.0", None), ("4.5", None), ("5.0", None),
         ("5.5", 5000)]

# The curve grid: 41 points from 0.30 to 3.30 um in 0.075 um steps.
CURVE_UM = [0.30 + 0.075 * k for k in range(41)]

# Wavelengths below this (um) are dropped: the VOTables open with
# 7 placeholder rows at lambda = 0, and the UV tail below this
# wavelength carries no photometric information the page uses.
MIN_LAM_UM = 1e-3

# erg cm^-2 s^-1 A^-1 -> W m^-2 um^-1 (per unit area: 1e-3 W/erg,
# 1e4 cm2/m2, 100 A/um cancel... net 1e-3 * 1e4 / 1e4 * ... = 10).
ERG_CM2_S_A_TO_W_M2_UM = 10.0

ROW_RE = re.compile(
    r"<TR>\s*<TD>([-+0-9.eE]+)</TD>\s*<TD>([-+0-9.eE]+)</TD>\s*</TR>")


def parse_pivot_um(site_py_path):
    """Parse the eight pivot wavelengths (um) out of site.py.

    The pivots are the "um" values in the SED_VEGA_ZEROPOINTS block,
    in the order U, B, V, R, I, J, H, K.

    Args:
        site_py_path: Path to src/airmass_gui/site.py.

    Returns:
        list[float]: The 8 pivot wavelengths in um.

    Raises:
        ValueError: If the block has no entries.
    """
    text = site_py_path.read_text(encoding="utf-8")
    start = text.index("var SED_VEGA_ZEROPOINTS = {")
    end = text.index("};", start)
    block = text[start:end]
    um = [float(m) for m in re.findall(r"um:\s*([0-9.]+)", block)]
    if len(um) != 8:
        raise ValueError(f"expected 8 pivots, found {len(um)}")
    return um


def parse_votable(path):
    """Read one VOTable model file into wavelength/flux arrays.

    Args:
        path: Path to the XML file.

    Returns:
        (lam_um, flux) tuple of numpy arrays: wavelength in um and
        flux in W m^-2 um^-1 per unit stellar surface area, with the
        lambda <= 0 placeholder rows dropped and consecutive
        duplicate wavelengths (rounding) collapsed by keeping the
        first flux.

    Raises:
        ValueError: If no rows survive, or any flux is not positive.
    """
    text = path.read_text(encoding="utf-8")
    lam = []
    flux = []
    for l_s, f_s in ROW_RE.findall(text):
        l = float(l_s)
        f = float(f_s)
        if l <= 0:
            continue
        lam.append(l)
        flux.append(f)
    lam = np.asarray(lam) / 10000.0  # A -> um
    flux = np.asarray(flux) * ERG_CM2_S_A_TO_W_M2_UM
    if lam.size == 0:
        raise ValueError(f"no rows in {path}")
    if not np.all(flux > 0):
        raise ValueError(f"non-positive flux in {path}")
    keep = np.concatenate(([True], lam[1:] != lam[:-1]))
    return lam[keep], flux[keep]


def interp_um(lam_um, flux, targets_um):
    """Interpolate a model onto target wavelengths, in log-log space.

    Args:
        lam_um: Wavelengths in um (strictly nondecreasing, from
            parse_votable).
        flux: Fluxes in W m^-2 um^-1 matching lam_um.
        targets_um: Target wavelengths in um, inside lam_um's range.

    Returns:
        numpy array of interpolated fluxes at targets_um.
    """
    log_l = np.log10(lam_um)
    log_f = np.log10(flux)
    return np.power(10.0, np.interp(np.log10(targets_um), log_l, log_f))


def sig7(x):
    """Round to 7 significant figures and return a Python float."""
    return float(f"{float(x):.7g}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", default="/tmp/btsettl",
                    help="directory holding the VOTable files")
    args = ap.parse_args()
    src = Path(args.src)

    pivots = parse_pivot_um(SITE_PY)
    print("pivots:", pivots)

    models = {}
    manifest_lines = []
    for logg_str, max_teff in LOGGS:
        for teff in TEFFS:
            if max_teff is not None and teff > max_teff:
                continue
            nnn = f"{teff // 100:03d}"
            matches = sorted(src.glob(f"lte{nnn}-{logg_str}-0.0*.xml"))
            if len(matches) != 1:
                raise ValueError(
                    f"{teff} K log g {logg_str}: {len(matches)} file(s)")
            path = matches[0]
            family = ("BT-Settl" if "BT-Settl" in path.name
                      else "BT-NextGen")
            lam, flux = parse_votable(path)
            band_flux = interp_um(lam, flux, np.asarray(pivots))
            curve = interp_um(lam, flux, np.asarray(CURVE_UM))
            models[f"{teff}-{logg_str}"] = {
                "teff_k": teff,
                "logg": float(logg_str),
                "family": family,
                "file": path.name,
                "band_flux": [sig7(x) for x in band_flux],
                "curve": [[sig7(u), sig7(f)]
                          for u, f in zip(CURVE_UM, curve)],
            }
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            manifest_lines.append(
                f"{digest}  {path.name}  {MIRROR_HOST}{path.name}"
                f"  {RETRIEVED}")
            print(teff, logg_str, family,
                  "band_flux U/K:", band_flux[0], band_flux[-1])
    manifest_lines.sort(key=lambda l: (
        int(l.split("  ")[1][3:6]),
        l.split("  ")[1].split("-")[1]))

    grid = {
        "source": {
            "collection": "SVO Theoretical Data Access Service, "
                          "BT-Settl / BT-NextGen",
            "creator": "Allard, Homeier, 2012",
            "reference": "2012RSPTA.370.2765A",
            "host": MIRROR_HOST.rstrip("/"),
            "retrieved": RETRIEVED,
            "logg_values": [4.0, 4.5, 5.0, 5.5],
            "meta": 0.0,
            "alpha": 0.0,
            "wavelength_unit": "um",
            "flux_unit": "W m^-2 um^-1 per unit stellar surface area",
            "flux_to_w_m2_um_minus1": ERG_CM2_S_A_TO_W_M2_UM,
            "note": "Fetched from the hover2pi/btsettl GitHub mirror of "
                    "the SVO grid (the SVO/CDS hosts are not reachable "
                    "from this machine; the mirror provides no "
                    "metallicity slices, so meta stays 0.0, and it "
                    "carries log g 5.5 only to 5000 K); the 10000 K "
                    "log g 4.5 file is preserved unedited at "
                    "tests/fixtures/btsettl_lte100_4p5.xml.",
        },
        "teff_pivots_um": [sig7(x) for x in pivots],
        "models": models,
    }
    GRID_PATH.write_text(json.dumps(grid, indent=1) + "\n",
                         encoding="utf-8")
    MANIFEST_PATH.write_text("\n".join(manifest_lines) + "\n",
                             encoding="utf-8")
    FIXTURE_XML.write_bytes(
        (src / "lte100-4.5-0.0a+0.0.BT-NextGen.7.dat.xml").read_bytes())
    print("wrote", GRID_PATH, MANIFEST_PATH, FIXTURE_XML)


if __name__ == "__main__":
    main()
