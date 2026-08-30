import json
import math
import tempfile
import unittest
from pathlib import Path
import sys


ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

from plotting_state import (
    SCHEMA_VERSION,
    AxisState,
    LayoutState,
    MarkerState,
    PlotStateError,
    PlottingState,
    trace_identity,
)


class PlottingStateTests(unittest.TestCase):
    def test_absent_and_malformed_old_settings_migrate_without_touching_unrelated_values(self):
        settings = {"na_ip": "synthetic.invalid", "future_feature": {"keep": True}}
        state = PlottingState.from_settings(settings)
        settings["plotting_state"] = state.to_dict()

        self.assertEqual(state.schema_version, SCHEMA_VERSION)
        self.assertEqual(state.split_count, 2)
        self.assertEqual(settings["future_feature"], {"keep": True})

        malformed = {
            "plotting_state": {
                "schema_version": 0,
                "split_count": "not-a-count",
                "aliases": ["not", "a", "mapping"],
                "panels": {"bad": {"chart_type": "Unknown"}},
            }
        }
        migrated = PlottingState.from_settings(malformed)
        self.assertEqual(migrated.split_count, 2)
        self.assertEqual(migrated.aliases, {})
        self.assertEqual(migrated.panels, {})

    def test_subplot_states_are_independent_and_round_trip(self):
        state = PlottingState()
        first = state.panel(1, "S11")
        second = state.panel(2, "S21")
        first.chart_type = "Phase"
        first.axes.set_x(1, 2, "GHz", (1e9, 3e9))
        first.axes.set_y(-90, 90)
        second.axes.set_x(1000, 2500, "MHz", (1e9, 3e9))
        second.axes.set_y(-70, -10)

        restored = PlottingState.from_settings({"plotting_state": state.to_dict()})
        self.assertEqual(restored.panel(1).chart_type, "Phase")
        self.assertEqual(restored.panel(1).axes.x_start_hz, 1e9)
        self.assertEqual(restored.panel(2).axes.x_stop_hz, 2.5e9)
        self.assertEqual(restored.panel(1).axes.y_min, -90)
        self.assertEqual(restored.panel(2).axes.y_min, -70)
        with self.assertRaises(PlotStateError):
            state.panel(0)
        state.panels[3] = type(first)(panel_id=1, parameters=["S11"])
        with self.assertRaisesRegex(PlotStateError, "Duplicate subplot"):
            state.validate()

    def test_numeric_axes_reject_all_adversarial_values_and_convert_units(self):
        axes = AxisState()
        axes.set_center_span(1500, 1000, "MHz", (1e9, 2e9))
        self.assertEqual((axes.x_start_hz, axes.x_stop_hz), (1e9, 2e9))
        axes.x_mode = "center_span"
        axes.set_y_center_span(-20, 40)
        axes.y_mode = "center_span"
        self.assertEqual((axes.y_min, axes.y_max), (-40, 0))

        axes.reset_x()
        axes.reset_y()
        self.assertEqual((axes.x_mode, axes.y_mode), ("center_span", "center_span"))

        invalid_x = [
            (2, 1, "GHz"),
            (1, 1, "GHz"),
            ("nan", 2, "GHz"),
            (1, "inf", "GHz"),
            (0.9, 2, "GHz"),
            (1, 2.1, "GHz"),
            (1, 2, "THz"),
        ]
        for start, stop, unit in invalid_x:
            with self.subTest(start=start, stop=stop, unit=unit):
                with self.assertRaises(PlotStateError):
                    AxisState().set_x(start, stop, unit, (1e9, 2e9))

        for minimum, maximum in [(1, 1), (2, 1), ("nan", 1), (0, "inf"), ("bad", 1)]:
            with self.subTest(minimum=minimum, maximum=maximum):
                with self.assertRaises(PlotStateError):
                    AxisState().set_y(minimum, maximum)

        for center, span in [(0, 0), (0, -1), ("nan", 1), (0, "inf")]:
            with self.subTest(center=center, span=span):
                with self.assertRaises(PlotStateError):
                    AxisState().set_y_center_span(center, span)

        for x_mode, y_mode in [("invalid", "min_max"), ("start_stop", "invalid")]:
            with self.subTest(x_mode=x_mode, y_mode=y_mode):
                with self.assertRaises(PlotStateError):
                    AxisState(x_mode=x_mode, y_mode=y_mode).validate()

    def test_layout_round_trip_validation_and_invalid_legacy_layout_is_isolated(self):
        state = PlottingState()
        panel = state.panel(1)
        panel.layout = LayoutState(left=0.2, right=0.95, bottom=0.15, top=0.9, wspace=0.3, hspace=0.4)
        restored = PlottingState.from_settings({"plotting_state": state.to_dict()})
        self.assertEqual(restored.panel(1).layout, panel.layout)
        self.assertEqual(restored.schema_version, SCHEMA_VERSION)

        invalid_layouts = [
            LayoutState(left=0.9, right=0.1),
            LayoutState(bottom=0.8, top=0.2),
            LayoutState(wspace=-0.1),
            LayoutState(hspace=1.1),
            LayoutState(left=math.nan),
        ]
        for layout in invalid_layouts:
            with self.subTest(layout=layout):
                with self.assertRaises(PlotStateError):
                    layout.validate()

        raw = {
            "plotting_state": {
                "schema_version": 2,
                "reference_path": "golden.s2p",
                "panels": {
                    "1": {
                        "panel_id": 1,
                        "parameters": ["S21"],
                        "axes": {
                            "x_auto": False,
                            "x_start_hz": 1e9,
                            "x_stop_hz": 2e9,
                            "y_auto": False,
                            "y_locked": True,
                            "y_min": -30,
                            "y_max": 0,
                        },
                        "layout": {"left": 0.95, "right": 0.1},
                        "markers": [{"marker_id": "M1", "frequency_hz": 1.5e9, "target_role": "Reference"}],
                        "selected_marker_id": "M1",
                    }
                },
            }
        }
        migrated_state = PlottingState.from_settings(raw)
        migrated = migrated_state.panel(1)
        self.assertEqual(migrated_state.reference_path, trace_identity("golden.s2p"))
        self.assertEqual((migrated.axes.x_start_hz, migrated.axes.x_stop_hz), (1e9, 2e9))
        self.assertEqual((migrated.axes.y_min, migrated.axes.y_max), (-30, 0))
        self.assertEqual([marker.marker_id for marker in migrated.markers], ["M1"])
        self.assertEqual(migrated.markers[0].target_role, "Reference")
        self.assertEqual(migrated.layout, LayoutState())

    def test_aliases_are_path_scoped_removable_and_duplicate_warning_is_explicit(self):
        with tempfile.TemporaryDirectory() as folder:
            first = Path(folder) / "one.s2p"
            second = Path(folder) / "two.s2p"
            state = PlottingState()
            self.assertFalse(state.set_alias(first, "Golden"))
            self.assertTrue(state.set_alias(second, "Golden"))
            self.assertIn("Golden (one.s2p", state.display_name(first))
            self.assertIn(str(Path(folder).resolve()), state.display_name(first))
            self.assertNotEqual(trace_identity(first), trace_identity(second))
            self.assertFalse(state.set_alias(first, ""))
            self.assertIn("one.s2p", state.display_name(first))
            self.assertIn(str(Path(folder).resolve()), state.display_name(first))
            self.assertIsNone(state.alias_for(Path(folder) / "moved.s2p"))

    def test_schema_v1_unlocked_manual_y_migrates_to_auto_but_locked_is_retained(self):
        raw = {
            "plotting_state": {
                "schema_version": 1,
                "panels": {
                    "1": {
                        "panel_id": 1,
                        "parameters": ["S11"],
                        "axes": {"y_auto": False, "y_locked": False, "y_min": -8, "y_max": 8},
                    },
                    "2": {
                        "panel_id": 2,
                        "parameters": ["S21"],
                        "axes": {"y_auto": False, "y_locked": True, "y_min": -20, "y_max": 20},
                    },
                },
            }
        }
        state = PlottingState.from_settings(raw)
        self.assertTrue(state.panel(1).axes.y_auto)
        self.assertIsNone(state.panel(1).axes.y_min)
        self.assertFalse(state.panel(2).axes.y_auto)
        self.assertTrue(state.panel(2).axes.y_locked)
        self.assertEqual((state.panel(2).axes.y_min, state.panel(2).axes.y_max), (-20, 20))

    def test_marker_ids_targets_persistence_and_nonfinite_rejection(self):
        state = PlottingState()
        panel = state.panel(1)
        first = panel.add_marker(1e9, "Latest")
        second = panel.add_marker(2e9, "Reference")
        second.reference_marker_id = first.marker_id
        restored = PlottingState.from_settings({"plotting_state": state.to_dict()})
        self.assertEqual([marker.marker_id for marker in restored.panel(1).markers], ["M1", "M2"])
        self.assertEqual(restored.panel(1).markers[1].reference_marker_id, "M1")
        panel.delete_marker(first.marker_id)
        self.assertIsNone(panel.markers[0].reference_marker_id)
        with self.assertRaises(PlotStateError):
            panel.add_marker(math.inf)
        panel.markers.append(MarkerState("M2", 3e9))
        with self.assertRaisesRegex(PlotStateError, "Duplicate marker"):
            panel.validate()


if __name__ == "__main__":
    unittest.main()
