import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2] / 'kicad-pcb-ai-workflow'
sys.path.insert(0, str(ROOT / 'scripts'))

from schematic_overlap import check_symbols, check_drawing_frame, check_discrete_groups, drawing_frame, layout_coverage, _layout_status, run


class SchematicOverlapTest(unittest.TestCase):
    def test_power_symbol_over_component_has_specific_finding(self):
        findings = []
        check_symbols([
            ('#PWR01', (0.0, 0.0, 8.0, 8.0), 'power:+3V3'),
            ('R1', (6.0, 4.0, 11.0, 10.0), 'Device:R'),
        ], [], 'root.kicad_sch', findings)
        finding = next(f for f in findings if f[3].get('rule') == 'POWER_SYMBOL.OVERLAP')
        self.assertIn('#PWR01', finding[2])
        self.assertIn('R1', finding[2])
        self.assertEqual(finding[3]['overlap_mm'], [6.0, 4.0, 8.0, 8.0])

    def test_component_component_overlap_is_detected(self):
        findings = []
        check_symbols([
            ('R1', (0.0, 0.0, 8.0, 8.0), 'Device:R'),
            ('C1', (6.0, 4.0, 11.0, 10.0), 'Device:C'),
        ], [], 'root.kicad_sch', findings)
        self.assertTrue(any(f[3].get('rule') == 'SYMBOL.OVERLAP' for f in findings))

    def test_power_reference_fallback_when_lib_id_missing(self):
        findings = []
        check_symbols([
            ('#PWR01', (0.0, 0.0, 8.0, 8.0), ''),
            ('C1', (7.0, 5.0, 12.0, 10.0), 'Device:C'),
        ], [], 'root.kicad_sch', findings)
        self.assertTrue(any(f[3].get('rule') == 'POWER_SYMBOL.OVERLAP' for f in findings))

    def test_nonoverlapping_power_symbol_is_clear(self):
        findings = []
        check_symbols([
            ('#PWR01', (0.0, 0.0, 8.0, 8.0), 'power:+3V3'),
            ('R1', (9.0, 0.0, 15.0, 6.0), 'Device:R'),
        ], [], 'root.kicad_sch', findings)
        self.assertEqual(findings, [])

    def test_missing_sheet_layout_cannot_report_clear(self):
        coverage = layout_coverage(['root.kicad_sch', 'child.kicad_sch'], [])
        self.assertFalse(coverage['complete'])
        self.assertEqual(coverage['missing_sheets'], ['child.kicad_sch', 'root.kicad_sch'])
        self.assertEqual(_layout_status([], coverage), 'INCOMPLETE')

    def test_complete_layout_without_findings_can_report_no_overlap(self):
        coverage = layout_coverage(['root.kicad_sch'], ['root.kicad_sch'])
        self.assertTrue(coverage['complete'])
        self.assertEqual(_layout_status([], coverage), 'NO_OVERLAP_DETECTED')

    def test_unexpected_layout_entry_keeps_report_incomplete(self):
        coverage = layout_coverage(['root.kicad_sch'], ['root.kicad_sch', 'typo.kicad_sch'])
        self.assertEqual(coverage['unexpected_sheets'], ['typo.kicad_sch'])
        self.assertEqual(_layout_status([], coverage), 'INCOMPLETE')

    def test_run_reports_incomplete_without_layouts(self):
        with (
            patch('schematic_overlap.sheets', return_value={'root.kicad_sch': {}}),
            patch('schematic_overlap.export_svg'),
            patch('schematic_overlap.svg_map', return_value={'root.kicad_sch': 'root.svg'}),
            patch('schematic_overlap.svg_texts', return_value=[]),
            patch('schematic_overlap.wire_segments', return_value=[]),
            patch('schematic_overlap.labels', return_value=[]),
            patch('schematic_overlap.check_frames'),
            patch('schematic_overlap.check_out_of_frame'),
            patch('schematic_overlap.check_text_pairs'),
            patch('schematic_overlap.drawing_frame', return_value=(None, None)),
            patch('schematic_overlap.svg_strokes', return_value=[]),
            patch('schematic_overlap.check_strokes'),
            patch('schematic_overlap.check_wire_text'),
            patch('schematic_overlap.check_labels'),
        ):
            report = run(Path.cwd(), Path('root.kicad_sch'), 'kicad-cli', {}, 2.54)

        self.assertEqual(report['status'], 'INCOMPLETE')
        self.assertEqual(report['layout_coverage']['missing_sheets'], ['root.kicad_sch'])
        self.assertEqual(report['pages']['root.kicad_sch']['layout'], 'not_provided')
        self.assertEqual(report['pages']['root.kicad_sch']['drawing_frame'], 'not_detected')

    def test_wire_crossing_drawing_frame_is_reported(self):
        findings = []
        frame = ((10.0, 10.0, 287.0, 200.0), (12.0, 12.0, 285.0, 198.0))
        self.assertTrue(check_drawing_frame('root.kicad_sch', frame, [], [], [((101.6, 29.21), (101.6, 8.89))], findings))
        rule = next(f for f in findings if f[3]['rule'] == 'OVER_FRAME.WIRE')
        self.assertEqual(rule[3]['segment'], [101.6, 8.89, 101.6, 29.21])

    def test_margin_band_art_is_exempt_but_content_text_is_not(self):
        findings = []
        frame = ((10.0, 10.0, 287.0, 200.0), (12.0, 12.0, 285.0, 198.0))
        texts = [{'text': '1', 'box': (35.0, 198.27, 36.44, 200.09)},
                 {'text': 'ECAT_PHY_RSTB', 'box': (8.92, 84.37, 23.94, 86.15)}]
        check_drawing_frame('root.kicad_sch', frame, texts, [], [], findings)
        self.assertEqual([f[3]['rule'] for f in findings], ['OVER_FRAME.TEXT'])

    def test_band_symbol_stroke_exempt_but_outside_border_reported(self):
        findings = []
        frame = ((10.0, 10.0, 287.0, 200.0), (12.0, 12.0, 285.0, 198.0))
        strokes = [{'kind': 'symbol', 'text': '', 'a': (11.0, 15.0), 'b': (11.0, 9.0), 'key': 'band'},
                   {'kind': 'symbol', 'text': '', 'a': (5.0, 100.0), 'b': (5.0, 90.0), 'key': 'out'},
                   {'kind': 'text', 'text': 'x', 'a': (5.0, 5.0), 'b': (6.0, 5.0), 'key': 't'}]
        check_drawing_frame('root.kicad_sch', frame, [], strokes, [], findings)
        self.assertEqual([f[3]['rule'] for f in findings], ['OVER_FRAME.SYMBOL'])

    def test_frame_without_inner_border_returns_false(self):
        findings = []
        self.assertFalse(check_drawing_frame('root.kicad_sch', ((10.0, 10.0, 287.0, 200.0), None), [], [], [((0.0, 0.0), (-5.0, 0.0))], findings))
        self.assertEqual(findings, [])

    def test_drawing_frame_parses_two_largest_rect_paths(self):
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 297 210">'
               '<path d="M 10 10 L 287 10 L 287 200 L 10 200 Z"/>'
               '<path d="M 12 12 L 285 12 L 285 198 L 12 198 Z"/>'
               '<path d="M 177 166 L 285 166 L 285 198 L 177 198 Z"/>'
               '<path d="M 1 1 L 3 2"/></svg>')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'page.svg'
            path.write_text(svg, encoding='utf-8')
            outer, inner = drawing_frame(path)
        self.assertEqual(outer, (10.0, 10.0, 287.0, 200.0))
        self.assertEqual(inner, (12.0, 12.0, 285.0, 198.0))

    def test_ungrouped_discrete_cluster_is_reported(self):
        components = [
            ('R1', (10.0, 20.0, 12.0, 26.0), 'Device:R'),
            ('R2', (22.0, 20.0, 24.0, 26.0), 'Device:R'),
            ('C1', (34.0, 20.0, 36.0, 26.0), 'Device:C'),
            ('U1', (60.0, 20.0, 80.0, 40.0), 'Ctl:MCU'),
        ]
        findings = []
        check_discrete_groups(components, [], 'root.kicad_sch', findings)
        finding = next(f for f in findings if f[3]['rule'] == 'DISCRETE_GROUP.UNGROUPED')
        self.assertEqual(finding[3]['refs'], ['C1', 'R1', 'R2'])
        self.assertEqual(finding[3]['bbox_mm'], [10.0, 20.0, 36.0, 26.0])

    def test_framed_discrete_cluster_is_clear(self):
        components = [
            ('R1', (10.0, 20.0, 12.0, 26.0), 'Device:R'),
            ('R2', (22.0, 20.0, 24.0, 26.0), 'Device:R'),
            ('C1', (34.0, 20.0, 36.0, 26.0), 'Device:C'),
        ]
        findings = []
        check_discrete_groups(components, [(8.0, 18.0, 38.0, 28.0)], 'root.kicad_sch', findings)
        self.assertEqual(findings, [])

    def test_cluster_below_min_parts_is_clear(self):
        components = [
            ('R1', (10.0, 20.0, 12.0, 26.0), 'Device:R'),
            ('R2', (22.0, 20.0, 24.0, 26.0), 'Device:R'),
        ]
        findings = []
        check_discrete_groups(components, [], 'root.kicad_sch', findings)
        self.assertEqual(findings, [])

    def test_power_symbols_do_not_count_as_discrete_members(self):
        components = [
            ('#PWR01', (10.0, 27.0, 12.0, 29.0), 'power:GND'),
            ('R1', (10.0, 20.0, 12.0, 26.0), 'Device:R'),
            ('C1', (22.0, 20.0, 24.0, 26.0), 'Device:C'),
        ]
        findings = []
        check_discrete_groups(components, [], 'root.kicad_sch', findings)
        self.assertEqual(findings, [])


if __name__ == '__main__':
    unittest.main()
