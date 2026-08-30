import json
from pathlib import Path
import tempfile
import unittest

from mkcal import (
    CalibrationConfig,
    CalibrationKitDefinition,
    CalibrationMethod,
    CalibrationWorkflow,
    CalSetLibrary,
    CorrectionMode,
    CorrectionSolver,
    FakeNetworkAnalyzerAdapter,
    SweepSettings,
    WorkflowError,
    WorkflowState,
    WorkflowValidationError,
)
from mkcal.models import SolverEvidence
from mkcal.workflow import STANDARD_SEQUENCE


class MKCalWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def config(
        self,
        method=CalibrationMethod.SOLT_UNKNOWN_THRU,
        mode=CorrectionMode.ANALYZER_RESIDENT,
        name="A007_CAL",
    ):
        sequence = STANDARD_SEQUENCE[method]
        return CalibrationConfig(
            name=name,
            method=method,
            correction_mode=mode,
            sweep=SweepSettings(
                ports=(1, 2),
                frequency_grid_hz=(1.0e9, 2.0e9, 3.0e9),
                power_dbm=-10.0,
                ifbw_hz=1000.0,
                averaging=4,
            ),
            cal_kit=CalibrationKitDefinition(
                name="SIM-KIT",
                version="1.0",
                connector_type="SIM-2PORT",
                standards={item: "simulated-definition" for item in sequence},
            ),
        )

    def workflow(self, adapter=None):
        return CalibrationWorkflow(adapter or FakeNetworkAnalyzerAdapter(), CalSetLibrary(self.folder / "calsets"))

    def test_all_simulated_methods_follow_acquire_verify_save_apply_states(self):
        methods = (
            CalibrationMethod.ECAL,
            CalibrationMethod.SOLT_UNKNOWN_THRU,
            CalibrationMethod.TRL,
            CalibrationMethod.LRM,
        )
        for method in methods:
            with self.subTest(method=method.value):
                adapter = FakeNetworkAnalyzerAdapter()
                original_state = adapter.snapshot_state()
                workflow = self.workflow(adapter)

                draft = workflow.run(self.config(method=method, name=f"CAL_{method.name}"))

                self.assertEqual(workflow.state, WorkflowState.READY_FOR_VERIFICATION)
                self.assertEqual(tuple(item.standard_id for item in draft.raw_measurements), STANDARD_SEQUENCE[method])
                self.assertEqual(adapter.state, original_state)
                self.assertEqual(adapter.restore_count, 1)
                self.assertFalse(draft.verification_passed)

                self.assertTrue(workflow.verify())
                self.assertEqual(workflow.state, WorkflowState.VERIFIED)
                self.assertEqual(adapter.restore_count, 2)
                saved = workflow.save_verified()
                self.assertEqual(workflow.state, WorkflowState.SAVED)
                self.assertEqual(saved.version, 1)
                workflow.apply()
                self.assertEqual(workflow.state, WorkflowState.APPLIED)
                self.assertEqual(adapter.applied_record_id, saved.record_id)

    def test_ecal_requires_capability_and_protocol(self):
        workflow = self.workflow(FakeNetworkAnalyzerAdapter(supports_ecal=False))

        self.assertFalse(workflow.ecal_enabled)
        with self.assertRaisesRegex(WorkflowValidationError, "E-Cal"):
            workflow.run(self.config(method=CalibrationMethod.ECAL))
        self.assertEqual(workflow.state, WorkflowState.IDLE)

    def test_abort_restores_previous_adapter_state(self):
        adapter = FakeNetworkAnalyzerAdapter()
        original_state = adapter.snapshot_state()
        workflow = self.workflow(adapter)
        adapter.on_measure = lambda _standard: workflow.abort()

        with self.assertRaisesRegex(WorkflowError, "aborted"):
            workflow.run(self.config())

        self.assertEqual(workflow.state, WorkflowState.ABORTED)
        self.assertTrue(adapter.abort_called)
        self.assertEqual(adapter.state, original_state)
        self.assertEqual(adapter.restore_count, 1)
        self.assertIsNone(workflow.current_calset)

    def test_acquisition_error_restores_previous_adapter_state(self):
        adapter = FakeNetworkAnalyzerAdapter(fail_on_standard="port_1_short")
        original_state = adapter.snapshot_state()
        workflow = self.workflow(adapter)

        with self.assertRaisesRegex(WorkflowError, "Synthetic acquisition failure"):
            workflow.run(self.config())

        self.assertEqual(workflow.state, WorkflowState.FAILED)
        self.assertTrue(adapter.abort_called)
        self.assertEqual(adapter.state, original_state)
        self.assertEqual(adapter.restore_count, 1)

    def test_verification_gate_blocks_save_and_apply(self):
        adapter = FakeNetworkAnalyzerAdapter(verification_passes=False)
        workflow = self.workflow(adapter)
        workflow.run(self.config())

        with self.assertRaisesRegex(WorkflowError, "verified, saved"):
            workflow.apply()
        with self.assertRaisesRegex(WorkflowError, "verified"):
            workflow.save_verified()
        self.assertFalse(workflow.verify())
        self.assertEqual(workflow.state, WorkflowState.VERIFICATION_FAILED)
        with self.assertRaises(WorkflowError):
            workflow.save_verified()
        with self.assertRaises(WorkflowError):
            workflow.apply()
        self.assertIsNone(adapter.applied_record_id)

    def test_host_side_apply_requires_independently_validated_solver_evidence(self):
        adapter = FakeNetworkAnalyzerAdapter()
        workflow = self.workflow(adapter)
        workflow.run(self.config(mode=CorrectionMode.HOST_SIDE))
        workflow.verify()
        workflow.save_verified()

        with self.assertRaisesRegex(WorkflowError, "independently validated solver"):
            workflow.apply()

        self.assertEqual(workflow.state, WorkflowState.SAVED)
        self.assertIsNone(adapter.applied_record_id)

    def test_host_side_apply_accepts_only_explicit_validated_solver_evidence(self):
        class ReviewedFixtureSolver(CorrectionSolver):
            def solve(self, config, raw_measurements):
                self.last_method = config.method
                self.measurement_count = len(raw_measurements)
                return SolverEvidence(
                    provider="reviewed-test-fixture",
                    version="golden-vector-1",
                    status="test-evidence-only",
                    evidence_reference="unit-test golden vector",
                    error_terms={"fixture": "not-production-correction-data"},
                    independently_validated=True,
                )

        adapter = FakeNetworkAnalyzerAdapter()
        solver = ReviewedFixtureSolver()
        workflow = CalibrationWorkflow(adapter, CalSetLibrary(self.folder / "calsets"), solver=solver)
        workflow.run(self.config(mode=CorrectionMode.HOST_SIDE))
        workflow.verify()
        saved = workflow.save_verified()
        workflow.apply()

        self.assertEqual(workflow.state, WorkflowState.APPLIED)
        self.assertEqual(adapter.applied_record_id, saved.record_id)
        self.assertEqual(solver.last_method, CalibrationMethod.SOLT_UNKNOWN_THRU)
        self.assertEqual(solver.measurement_count, len(STANDARD_SEQUENCE[CalibrationMethod.SOLT_UNKNOWN_THRU]))

    def test_apply_error_restores_state_and_fails_closed(self):
        adapter = FakeNetworkAnalyzerAdapter(fail_on_apply=True)
        workflow = self.workflow(adapter)
        workflow.run(self.config())
        workflow.verify()
        workflow.save_verified()
        state_before_apply = adapter.snapshot_state()

        with self.assertRaisesRegex(WorkflowError, "Synthetic apply failure"):
            workflow.apply()

        self.assertEqual(workflow.state, WorkflowState.FAILED)
        self.assertEqual(adapter.state, state_before_apply)
        self.assertTrue(adapter.abort_called)
        self.assertEqual(adapter.restore_count, 3)

    def test_calset_library_creates_versions_without_overwrite(self):
        library = CalSetLibrary(self.folder / "calsets")

        first_workflow = CalibrationWorkflow(FakeNetworkAnalyzerAdapter(), library)
        first_workflow.run(self.config(name="Production Fixture"))
        first_workflow.verify()
        first = first_workflow.save_verified()
        first_path = first_workflow.saved_path
        original_bytes = first_path.read_bytes()

        second_workflow = CalibrationWorkflow(FakeNetworkAnalyzerAdapter(), library)
        second_workflow.run(self.config(method=CalibrationMethod.TRL, name="Production Fixture"))
        second_workflow.verify()
        second = second_workflow.save_verified()

        self.assertEqual((first.version, second.version), (1, 2))
        self.assertEqual(first.family_id, second.family_id)
        self.assertNotEqual(first.record_id, second.record_id)
        self.assertEqual(first_path.read_bytes(), original_bytes)
        self.assertNotEqual(first_workflow.saved_path, second_workflow.saved_path)
        self.assertEqual([item.version for item in library.list_calsets()], [1, 2])

        payload = json.loads(second_workflow.saved_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["analyzer"]["firmware"], "sim-1.0")
        self.assertEqual(payload["sweep"]["ports"], [1, 2])
        self.assertEqual(payload["sweep"]["frequency_grid_hz"], [1.0e9, 2.0e9, 3.0e9])
        self.assertEqual(payload["sweep"]["power_dbm"], -10.0)
        self.assertEqual(payload["sweep"]["ifbw_hz"], 1000.0)
        self.assertEqual(payload["sweep"]["averaging"], 4)
        self.assertEqual(payload["cal_kit"]["version"], "1.0")
        self.assertTrue(payload["raw_measurements"])
        self.assertEqual(payload["solver_evidence"]["status"], "simulated-analyzer-evidence")
        self.assertTrue(payload["verification_results"][-1]["passed"])
        self.assertTrue(payload["audit_log"])

    def test_invalid_sweep_is_rejected_before_adapter_state_changes(self):
        adapter = FakeNetworkAnalyzerAdapter()
        workflow = self.workflow(adapter)
        config = self.config()
        invalid = CalibrationConfig(
            name=config.name,
            method=config.method,
            correction_mode=config.correction_mode,
            sweep=SweepSettings((1, 1), (2.0e9, 1.0e9), -10.0, 0.0, 0),
            cal_kit=config.cal_kit,
        )

        with self.assertRaises(WorkflowValidationError):
            workflow.run(invalid)

        self.assertEqual(workflow.state, WorkflowState.IDLE)
        self.assertEqual(adapter.restore_count, 0)


if __name__ == "__main__":
    unittest.main()
