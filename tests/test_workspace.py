"""Unit tests for airmass_gui.workspace (workspace JSON save/load)."""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from airmass_gui.workspace import load, new_workspace, save


class WorkspaceTest(unittest.TestCase):
    """Save/load round-trips and default-filling."""
    def test_roundtrip(self):
        """save then load preserves objects, observatory, and time_range."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            ws = new_workspace()
            ws["objects"].append({"name": "Sirius", "ra": "06:45:08.867", "dec": "-16:42:58.02", "color": "#ff7f0e"})
            save(path, ws)
            data = load(path)
            self.assertEqual(data["objects"], ws["objects"])
            self.assertEqual(data["observatory"]["name"], ws["observatory"]["name"])
            self.assertEqual(data["time_range"], ws["time_range"])
            self.assertIn("modified", data)

    def test_load_partial(self):
        """Missing keys in a saved file are filled with defaults."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            path.write_text(json.dumps({"version": 1, "objects": []}))
            data = load(path)
            self.assertEqual(data["objects"], [])
            self.assertIn("observatory", data)
            self.assertIn("time_range", data)

    def test_new_workspace_notes_blank(self):
        """A fresh workspace carries a blank notes field."""
        self.assertEqual(new_workspace()["notes"], "")

    def test_load_keeps_saved_notes(self):
        """Saved notes survive the load merge; unknown keys are still dropped."""
        ws = new_workspace()
        ws["notes"] = "M31 best after 21:00 local."
        ws["bogus"] = "drop me"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            save(path, ws)
            data = load(path)
        self.assertEqual(data["notes"], "M31 best after 21:00 local.")
        self.assertNotIn("bogus", data)

    def test_roundtrip_reference_role_fields(self):
        """kind 'reference' and calOf are free per-object fields that round-trip."""
        ws = new_workspace()
        ws["objects"] = [
            {"name": "Vega", "ra": "18:36:56.30142", "dec": "+38:47:01.04281",
             "color": "#1f77b4"},
            {"name": "HD 181384", "ra": "18:47:40.05", "dec": "+37:59:16.5",
             "color": "#ff7f0e", "kind": "reference", "calOf": "Vega",
             "mag": 5.25, "spec": "G9III"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            save(path, ws)
            data = load(path)
        self.assertEqual(data["objects"][1]["kind"], "reference")
        self.assertEqual(data["objects"][1]["calOf"], "Vega")
        self.assertEqual(data["objects"][1]["mag"], 5.25)
        self.assertEqual(data["objects"][1]["spec"], "G9III")
        self.assertNotIn("kind", data["objects"][0])
        self.assertNotIn("calOf", data["objects"][0])

    def test_roundtrip_hidden_flag(self):
        """hidden is a free per-object flag that round-trips (chart-only show/hide)."""
        ws = new_workspace()
        ws["objects"] = [
            {"name": "Vega", "ra": "18:36:56.30142", "dec": "+38:47:01.04281",
             "color": "#1f77b4"},
            {"name": "Procyon", "ra": "07:39:23.32", "dec": "+05:18:14.4",
             "color": "#ff7f0e", "hidden": True},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            save(path, ws)
            data = load(path)
        self.assertIs(data["objects"][1]["hidden"], True)
        self.assertNotIn("hidden", data["objects"][0])

    def test_load_migrates_renamed_preset(self):
        """Old preset display names are rewritten to the current names on load."""
        ws = new_workspace()
        ws["observatory"] = {
            "name": "LBT (Large Binocular Telescope)",
            "lat": 32.44278,
            "lon": -111.155,
            "elevation_m": 2400.0,
            "timezone": "America/Phoenix",
            "preset": "LBT (Large Binocular Telescope)",
        }
        ws["objects"] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            save(path, ws)
            data = load(path)
        self.assertEqual(data["observatory"]["preset"], "Mount Graham (LBT)")
        self.assertEqual(data["observatory"]["name"], "Mount Graham (LBT)")

    def test_load_preset_is_authoritative(self):
        """A saved preset name overwrites the stored site numbers.

        The preset table is authoritative: a workspace saved under a
        preset name with out-of-date numbers (e.g. the pre-audit LBT
        row at 32.44278, -111.155, 2400 m) loads with the table's
        coordinates.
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
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            save(path, ws)
            data = load(path)
        obs = data["observatory"]
        self.assertEqual(obs["preset"], "Mount Graham (LBT)")
        self.assertAlmostEqual(obs["lat"], 32.70131, places=5)
        self.assertAlmostEqual(obs["lon"], -109.88906, places=5)
        self.assertAlmostEqual(obs["elevation_m"], 3221.0, places=4)
        self.assertEqual(obs["timezone"], "America/Phoenix")

    def test_load_authoritative_after_rename(self):
        """The rename happens first, then the preset table applies.

        A state saved under the older name "LBT (Large Binocular
        Telescope)" loads as "Mount Graham (LBT)" with the table's
        numbers, not the stored ones.
        """
        ws = new_workspace()
        ws["observatory"] = {
            "name": "LBT (Large Binocular Telescope)",
            "lat": 32.44278,
            "lon": -111.155,
            "elevation_m": 2400.0,
            "timezone": "America/Phoenix",
            "preset": "LBT (Large Binocular Telescope)",
        }
        ws["objects"] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            save(path, ws)
            data = load(path)
        obs = data["observatory"]
        self.assertEqual(obs["preset"], "Mount Graham (LBT)")
        self.assertEqual(obs["name"], "Mount Graham (LBT)")
        self.assertAlmostEqual(obs["lat"], 32.70131, places=5)
        self.assertAlmostEqual(obs["lon"], -109.88906, places=5)
        self.assertAlmostEqual(obs["elevation_m"], 3221.0, places=4)

    def test_load_no_preset_keeps_saved_numbers(self):
        """An observatory without a preset name is left as saved."""
        ws = new_workspace()
        ws["observatory"] = {
            "name": "Custom site",
            "lat": 32.44278,
            "lon": -111.155,
            "elevation_m": 2400.0,
            "timezone": "America/Phoenix",
        }
        ws["objects"] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace.json"
            save(path, ws)
            data = load(path)
        obs = data["observatory"]
        self.assertAlmostEqual(obs["lat"], 32.44278, places=5)
        self.assertAlmostEqual(obs["lon"], -111.155, places=5)
        self.assertAlmostEqual(obs["elevation_m"], 2400.0, places=4)

    def test_save_creates_dirs_and_updates_modified(self):
        """save creates parent directories, sets modified, leaves no .tmp."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "dir" / "workspace.json"
            data = new_workspace()
            save(path, data)
            modified = json.loads(path.read_text())["modified"]
            datetime.fromisoformat(modified)  # must parse
            self.assertFalse(path.with_suffix(".tmp").exists())

    def test_default_object_is_vega(self):
        """The default workspace is Vega at LBT."""
        ws = new_workspace()
        self.assertEqual(ws["objects"][0]["name"], "Vega")
        self.assertEqual(ws["observatory"]["name"], "Mount Graham (LBT)")
