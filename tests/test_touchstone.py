import tempfile
import unittest
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).parents[1]))
from touchstone import group_delay_seconds, load_csv, load_touchstone


class TouchstoneTests(unittest.TestCase):
    def _file(self, suffix: str, content: str) -> Path:
        folder = Path(tempfile.mkdtemp())
        path = folder / f"sample{suffix}"
        path.write_text(content, encoding="utf-8")
        return path

    @staticmethod
    def _s4p_ri_row(real_offset: int = 0) -> str:
        values = []
        for output_port in range(1, 5):
            for input_port in range(1, 5):
                real = real_offset + 10 * output_port + input_port
                values.extend((real, real / 100))
        return " ".join(map(str, values))

    def test_s1p_ri_parsing(self):
        path = self._file(".s1p", "# GHz S RI R 50\n1 1.25 -0.5\n")
        data = load_touchstone(path)

        self.assertEqual(data.ports, 1)
        self.assertEqual(data.frequency_hz[0], 1e9)
        self.assertEqual(data.s.shape, (1, 1, 1))
        self.assertEqual(data.s[0, 0, 0], 1.25 - 0.5j)

    def test_s2p_ri_ordering(self):
        path = self._file(".s2p", "# MHz S RI R 50\n100 1 0 2 0 3 0 4 0\n")
        data = load_touchstone(path)
        self.assertEqual(data.ports, 2)
        self.assertEqual(data.frequency_hz[0], 100e6)
        np.testing.assert_allclose(data.s[0], [[1, 3], [2, 4]])

    def test_s4p_asymmetric_ri_ordering(self):
        path = self._file(
            ".s4p",
            "# MHz S RI R 50\n100 " + self._s4p_ri_row() + "\n",
        )

        data = load_touchstone(path)

        expected = np.asarray([
            [11 + 0.11j, 12 + 0.12j, 13 + 0.13j, 14 + 0.14j],
            [21 + 0.21j, 22 + 0.22j, 23 + 0.23j, 24 + 0.24j],
            [31 + 0.31j, 32 + 0.32j, 33 + 0.33j, 34 + 0.34j],
            [41 + 0.41j, 42 + 0.42j, 43 + 0.43j, 44 + 0.44j],
        ])
        np.testing.assert_allclose(data.s[0], expected)
        self.assertEqual(data.s.shape, (1, 4, 4))
        self.assertEqual(data.s[0, 0, 0], 11 + 0.11j)  # S11
        self.assertEqual(data.s[0, 0, 1], 12 + 0.12j)  # S12
        self.assertEqual(data.s[0, 1, 0], 21 + 0.21j)  # S21
        self.assertEqual(data.s[0, 0, 2], 13 + 0.13j)  # S13
        self.assertEqual(data.s[0, 2, 0], 31 + 0.31j)  # S31
        self.assertEqual(data.s[0, 1, 3], 24 + 0.24j)  # S24
        self.assertEqual(data.s[0, 3, 1], 42 + 0.42j)  # S42
        self.assertEqual(data.s[0, 3, 3], 44 + 0.44j)  # S44
        self.assertNotEqual(data.s[0, 0, 1], data.s[0, 1, 0])
        self.assertNotEqual(data.s[0, 0, 2], data.s[0, 2, 0])
        self.assertNotEqual(data.s[0, 0, 3], data.s[0, 3, 0])
        self.assertNotEqual(data.s[0, 1, 3], data.s[0, 3, 1])

    def test_s4p_multiple_frequency_points_use_row_wise_ordering(self):
        path = self._file(
            ".s4p",
            "# MHz S RI R 50\n"
            "100 " + self._s4p_ri_row() + "\n"
            "200 " + self._s4p_ri_row(100) + "\n",
        )

        data = load_touchstone(path)

        np.testing.assert_allclose(data.frequency_hz, [100e6, 200e6])
        self.assertEqual(data.s.shape, (2, 4, 4))
        self.assertEqual(data.s[0, 0, 1], 12 + 0.12j)
        self.assertEqual(data.s[0, 1, 0], 21 + 0.21j)
        self.assertEqual(data.s[1, 0, 1], 112 + 1.12j)
        self.assertEqual(data.s[1, 1, 0], 121 + 1.21j)
        self.assertEqual(data.s[1, 3, 3], 144 + 1.44j)

    def test_s4p_incomplete_or_excess_data_is_rejected(self):
        valid_tokens = self._s4p_ri_row().split()
        cases = {
            "insufficient": valid_tokens[:-1],
            "excess": valid_tokens + ["999"],
        }
        for label, tokens in cases.items():
            with self.subTest(label=label):
                path = self._file(
                    ".s4p",
                    "# MHz S RI R 50\n100 " + " ".join(tokens) + "\n",
                )
                with self.assertRaisesRegex(ValueError, "데이터 열 수가 올바르지 않습니다"):
                    load_touchstone(path)

    def test_s2p_db_parsing_preserves_legacy_ordering(self):
        path = self._file(
            ".s2p",
            "# GHz S DB R 50\n1 0 0 -6 90 -12 180 -18 -90\n",
        )
        data = load_touchstone(path)

        self.assertAlmostEqual(abs(data.s[0, 0, 0]), 1.0)  # S11
        self.assertAlmostEqual(abs(data.s[0, 1, 0]), 10 ** (-6 / 20))  # S21
        self.assertAlmostEqual(abs(data.s[0, 0, 1]), 10 ** (-12 / 20))  # S12
        self.assertAlmostEqual(abs(data.s[0, 1, 1]), 10 ** (-18 / 20))  # S22

    def test_s2p_ma_parsing_preserves_legacy_ordering(self):
        path = self._file(
            ".s2p",
            "# GHz S MA R 50\n1 1 0 2 90 3 180 4 -90\n",
        )
        data = load_touchstone(path)

        np.testing.assert_allclose(
            data.s[0],
            [[1 + 0j, -3 + 0j], [0 + 2j, 0 - 4j]],
            atol=1e-12,
        )

    def test_db_conversion(self):
        path = self._file(".s1p", "# GHz S DB R 50\n1 -6 90\n")
        data = load_touchstone(path)
        self.assertAlmostEqual(abs(data.s[0, 0, 0]), 10 ** (-6 / 20))
        self.assertAlmostEqual(np.angle(data.s[0, 0, 0], deg=True), 90)

    def test_unsupported_data_format_tokens_are_rejected(self):
        for data_format in ("XYZ", "MAG", "REAL", ""):
            with self.subTest(data_format=data_format):
                option = f"# GHz S {data_format} R 50".rstrip()
                path = self._file(".s1p", f"{option}\n1 1 0\n")
                with self.assertRaisesRegex(ValueError, "data format|option line"):
                    load_touchstone(path)

    def test_option_line_requires_literal_r_one_positive_finite_reference_and_no_garbage(self):
        invalid_options = (
            "# Hz S RI X 50",
            "# Hz S RI R bogus",
            "# Hz S RI R 50 GARBAGE",
            "# Hz S RI R nan",
            "# Hz S RI R inf",
            "# Hz S RI R 0",
            "# Hz S RI R -50",
        )
        for option in invalid_options:
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "option|impedance"):
                load_touchstone(self._file(".s1p", f"{option}\n1e9 1 0\n"))

        valid = load_touchstone(
            self._file(".s1p", "# Hz S RI R 50 ! inline comment\n1e9 1 0\n")
        )
        self.assertEqual(valid.frequency_hz[0], 1e9)

    def test_nonfinite_or_nonmonotonic_capture_values_are_rejected(self):
        cases = (
            "# GHz S RI R 50\nnan 1 0\n",
            "# GHz S RI R 50\n1 nan 0\n",
            "# GHz S RI R 50\n2 1 0\n1 1 0\n",
        )
        for content in cases:
            with self.subTest(content=content):
                with self.assertRaises(ValueError):
                    load_touchstone(self._file(".s1p", content))

    def test_non_s_network_parameters_are_rejected(self):
        for parameter in ("Z", "Y", "H", "G", "T"):
            with self.subTest(parameter=parameter):
                path = self._file(".s1p", f"# GHz {parameter} RI R 50\n1 1 0\n")
                with self.assertRaisesRegex(ValueError, "Unsupported Touchstone network parameter"):
                    load_touchstone(path)

    def test_unsupported_touchstone_2_matrix_order_is_rejected(self):
        structures = (
            "[Matrix Format] Lower",
            "[Two-Port Data Order] 12_21",
            "[Mixed-Mode Order] S1,S2",
        )
        for structure in structures:
            with self.subTest(structure=structure):
                path = self._file(
                    ".s2p",
                    f"[Version] 2.0\n[Number of Ports] 2\n{structure}\n"
                    "# GHz S RI R 50\n[Network Data]\n1 1 0 2 0 3 0 4 0\n[End]\n",
                )
                with self.assertRaisesRegex(ValueError, "Unsupported Touchstone 2.x structure"):
                    load_touchstone(path)

    def test_csv_db_phase_and_group_delay(self):
        path = self._file(
            ".csv",
            "Frequency (GHz),S11 Log Mag (dB),S11 Phase (deg),S21 DB,S21 Phase\n"
            "1,-10,-36,-1,-72\n2,-11,-72,-2,-144\n3,-12,-108,-3,-216\n",
        )
        data = load_csv(path)
        self.assertEqual(data.ports, 2)
        self.assertEqual(len(data.frequency_hz), 3)
        self.assertAlmostEqual(abs(data.s[0, 0, 0]), 10 ** (-10 / 20))
        delay = group_delay_seconds(data.s[:, 0, 0], data.frequency_hz)
        np.testing.assert_allclose(delay, np.full(3, 0.1e-9), rtol=1e-10)

    def test_csv_real_imag(self):
        path = self._file(".csv", "Freq MHz,S11 Real,S11 Imag\n100,0.5,-0.25\n")
        data = load_csv(path)
        self.assertEqual(data.frequency_hz[0], 100e6)
        self.assertEqual(data.s[0, 0, 0], 0.5 - 0.25j)

    def test_csv_missing_parameters_are_unavailable_not_zero(self):
        path = self._file(
            ".csv",
            "Freq MHz,S11 Real,S11 Imag,S21 Real,S21 Imag\n"
            "100,0.5,-0.25,0.8,0.1\n",
        )
        data = load_csv(path)

        self.assertTrue(np.isnan(data.s[0, 0, 1].real))
        self.assertTrue(np.isnan(data.s[0, 1, 1].real))
        self.assertEqual(data.s[0, 1, 0], 0.8 + 0.1j)


if __name__ == "__main__":
    unittest.main()
