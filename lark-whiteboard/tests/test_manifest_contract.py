"""Manifest compiler contract for native system diagrams."""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from native_nodes import compile_diagram, normalise_manifest


def sample():
    return {
        'diagram': {'title': 'TX chain'},
        'nodes': [
            {'id': 'source', 'type': 'shape', 'shape': 'ellipse', 'x': 20, 'y': 40,
             'width': 160, 'height': 100, 'text': 'IF source\n750 MBaud',
             'ports': [{'id': 'out', 'side': 'right', 'offset': .5}]},
            {'id': 'filter', 'type': 'shape', 'shape': 'parallelogram', 'x': 260, 'y': 40,
             'width': 180, 'height': 100, 'text': 'BPF 98–105 GHz'},
            {'id': 'decision', 'type': 'shape', 'shape': 'diamond', 'x': 520, 'y': 30,
             'width': 160, 'height': 120, 'text': 'locked?'},
            {'id': 'note', 'type': 'text', 'x': 20, 'y': 210, 'width': 300, 'height': 40,
             'text': '标定时换接'},
        ],
        'groups': [{'id': 'tx', 'label': 'TX', 'members': ['source', 'filter']}],
        'connections': [
            {'id': 'c1', 'start_id': 'source', 'end_id': 'filter', 'start_anchor': {'side': 'right'},
             'end_anchor': {'side': 'left'}, 'label': '8× LO'},
            {'id': 'c2', 'start_id': 'filter', 'end_id': 'decision', 'shape': 'right_angled_polyline',
             'border_style': 'dash', 'start_arrow': 'none', 'end_arrow': 'triangle_arrow'},
        ],
    }


class ManifestCompiler(unittest.TestCase):
    def test_repeated_background_priorities_produce_99_distinct_layers(self):
        modules = [dict(id=f'module-{i}', x=i * 120, y=0, width=100, height=80)
                   for i in range(91)]
        backgrounds = [dict(id=f'background-{i}', x=0, y=0, width=12000, height=200,
                            z_index=0, border_style='dash', fill_color='#e8f0fe')
                       for i in range(4)]
        shapes = modules[:2] + backgrounds[:2] + modules[2:] + backgrounds[2:]
        lines = [dict(id=f'line-{i}', start_id=f'module-{i}', end_id=f'module-{i + 1}')
                 for i in range(4)]
        expected = [n['id'] for n in backgrounds + modules + lines]
        for node_key, line_key in (('shapes', 'connectors'), ('nodes', 'connections')):
            with self.subTest(input=node_key):
                raw = compile_diagram({node_key: shapes, line_key: lines})
                self.assertEqual([n['id'] for n in raw['nodes']], expected)
                self.assertEqual([n['z_index'] for n in raw['nodes']], list(range(99)))
                self.assertTrue(all(n['style']['fill_opacity'] == 100 for n in raw['nodes'][:4]))

    def test_explicit_and_default_priorities_are_stable_across_node_types(self):
        spec = sample()
        spec['nodes'][0]['z_index'] = 2
        spec['nodes'][2]['z_index'] = 0
        spec['nodes'][3]['z_index'] = 1
        spec['connections'][0]['z_index'] = 0
        original = copy.deepcopy(spec)
        nodes, ports, groups = normalise_manifest(spec)
        self.assertEqual([n['id'] for n in nodes], ['decision', 'c1', 'filter', 'note', 'source', 'c2'])
        self.assertEqual([n['z_index'] for n in nodes], list(range(6)))
        self.assertEqual(compile_diagram(spec), {'nodes': nodes})
        self.assertEqual(ports['source']['out'], {'side': 'right', 'offset': .5})
        self.assertEqual(groups, original['groups'])
        self.assertEqual(spec, original)

    def test_default_and_explicit_ties_preserve_legacy_input_order(self):
        spec = {'shapes': [dict(id='a', x=0, y=0, width=100, height=80),
                           dict(id='b', x=200, y=0, width=100, height=80, z_index=1)],
                'connectors': [dict(id='c1', start_id='a', end_id='b', z_index=2),
                               dict(id='c2', start_id='b', end_id='a')]}
        original = copy.deepcopy(spec)
        raw = compile_diagram(spec)
        self.assertEqual([n['id'] for n in raw['nodes']], ['a', 'b', 'c1', 'c2'])
        self.assertEqual([n['z_index'] for n in raw['nodes']], list(range(4)))
        self.assertEqual(spec, original)

    def test_empty_single_and_sparse_priorities_are_compacted(self):
        for key in ('shapes', 'nodes'):
            with self.subTest(input=key):
                self.assertEqual(compile_diagram({key: []}), {'nodes': []})
                a = dict(id='a', x=0, y=0, width=100, height=80, z_index=100)
                b = dict(id='b', x=200, y=0, width=100, height=80, z_index=7)
                self.assertEqual(compile_diagram({key: [a]})['nodes'][0]['z_index'], 0)
                nodes = compile_diagram({key: [a, b]})['nodes']
                self.assertEqual([(n['id'], n['z_index']) for n in nodes], [('b', 0), ('a', 1)])

    def test_invalid_priorities_reject_for_shapes_text_and_connections(self):
        legacy = {'shapes': [dict(id='a', x=0, y=0, width=100, height=80),
                             dict(id='b', x=200, y=0, width=100, height=80)],
                  'connectors': [dict(id='c', start_id='a', end_id='b')]}
        for source, key, index in ((legacy, 'shapes', 0), (legacy, 'connectors', 0),
                                   (sample(), 'nodes', 0), (sample(), 'nodes', 3),
                                   (sample(), 'connections', 0)):
            for value in (-1, True, False, 0.5, 1.0, float('nan'), float('inf'), '0', None, [], {}):
                with self.subTest(input=key, index=index, value=value):
                    spec = copy.deepcopy(source)
                    spec[key][index]['z_index'] = value
                    with self.assertRaisesRegex(ValueError, 'z_index must be a nonnegative integer'):
                        compile_diagram(spec)

    def test_all_native_shapes_text_and_bound_connectors(self):
        raw = compile_diagram(sample())
        nodes = {n['id']: n for n in raw['nodes']}
        self.assertEqual([nodes[i]['composite_shape']['type'] for i in ('source', 'filter', 'decision')],
                         ['ellipse', 'parallelogram', 'diamond'])
        self.assertEqual(nodes['note']['type'], 'text_shape')
        self.assertEqual(nodes['source']['text']['text'], 'IF source\n750 MBaud')
        for key in ('c1', 'c2'):
            line = nodes[key]
            self.assertEqual(line['connector']['start_object']['id'], line['connector']['start']['attached_object']['id'])
            self.assertEqual(line['connector']['end_object']['id'], line['connector']['end']['attached_object']['id'])
        self.assertEqual(nodes['c1']['connector']['captions']['data'][0]['text'], '8× LO')
        self.assertEqual(nodes['c2']['connector']['shape'], 'right_angled_polyline')
        self.assertEqual(nodes['c2']['connector']['end']['arrow_style'], 'triangle_arrow')

    def test_port_aliases_are_recorded_without_guessing(self):
        spec = sample()
        spec['nodes'][0]['ports'].append({'id': 'monitor', 'side': 'bottom', 'offset': .25})
        raw, ports, groups = normalise_manifest(spec)
        self.assertEqual(ports['source']['monitor'], {'side': 'bottom', 'offset': .25})
        self.assertTrue(any(n['id'] == 'source' for n in raw))

    def test_groups_are_manifest_metadata_not_fake_raw_nodes(self):
        raw, ports, groups = normalise_manifest(sample())
        self.assertEqual(groups, [{'id': 'tx', 'label': 'TX', 'members': ['source', 'filter']}])
        self.assertFalse(any(n['type'] == 'group' for n in raw))

    def test_invalid_manifest_stops_before_raw(self):
        bad = sample()
        bad['connections'][0]['end_id'] = 'missing'
        with self.assertRaisesRegex(ValueError, 'same manifest'):
            compile_diagram(bad)
        bad = sample()
        bad['nodes'][0]['ports'][0]['side'] = 'diagonal'
        with self.assertRaisesRegex(ValueError, 'Invalid shape port'):
            compile_diagram(bad)

    def test_connection_can_reference_a_declared_port(self):
        spec = sample()
        spec['nodes'][0]['ports'].append({'id': 'monitor', 'side': 'bottom', 'offset': .25})
        spec['connections'][0]['start_port'] = 'out'
        raw = compile_diagram(spec)
        line = next(n for n in raw['nodes'] if n['id'] == 'c1')
        self.assertEqual(line['connector']['start_object']['snap_to'], 'right')

    def test_connection_unknown_port_rejects_before_raw(self):
        spec = sample()
        spec['connections'][0]['start_port'] = 'not-a-port'
        with self.assertRaisesRegex(ValueError, 'unknown port'):
            compile_diagram(spec)

    def test_manifest_preserves_ports_and_container_intent_separately(self):
        raw, ports, groups = normalise_manifest(sample())
        self.assertEqual(ports['source']['out'], {'side': 'right', 'offset': .5})
        self.assertEqual(groups, [{'id': 'tx', 'label': 'TX', 'members': ['source', 'filter']}])
        self.assertFalse(any(n.get('type') == 'group' for n in raw))

    def test_manifest_rejects_cross_group_duplicate_membership(self):
        spec = sample()
        spec['groups'].append({'id': 'rx', 'members': ['filter']})
        with self.assertRaisesRegex(ValueError, 'only one container group'):
            compile_diagram(spec)

    def test_manifest_connection_requires_same_batch_shapes(self):
        spec = sample()
        spec['connections'][0]['start_id'] = 'old'
        with self.assertRaisesRegex(ValueError, 'same manifest'):
            compile_diagram(spec)

    def test_manifest_supports_reverse_and_orthogonal_connections(self):
        spec = sample()
        spec['connections'][0]['start_anchor'] = {'side': 'bottom', 'offset': .25}
        spec['connections'][0]['end_anchor'] = {'side': 'top', 'offset': .75}
        spec['connections'][0]['shape'] = 'right_angled_polyline'
        raw = compile_diagram(spec)
        connector = next(n for n in raw['nodes'] if n['id'] == 'c1')
        self.assertEqual(connector['connector']['start_object']['snap_to'], 'bottom')
        self.assertEqual(connector['connector']['end_object']['snap_to'], 'top')
        self.assertEqual(connector['connector']['shape'], 'right_angled_polyline')
    def test_legacy_input_still_compiles(self):
        raw = compile_diagram({'shapes': [{'id': 'a', 'x': 0, 'y': 0, 'width': 10, 'height': 10},
                                         {'id': 'b', 'x': 20, 'y': 0, 'width': 10, 'height': 10}],
                               'connectors': [{'id': 'c', 'start_id': 'a', 'end_id': 'b'}]})
        self.assertEqual([n['type'] for n in raw['nodes']], ['composite_shape', 'composite_shape', 'connector'])

    def test_typography_opacity_and_connector_width_options_compile(self):
        spec = {
            'nodes': [
                {'id': 'card', 'type': 'shape', 'shape': 'round_rect', 'x': 0, 'y': 0, 'width': 200, 'height': 100,
                 'text': 'Title', 'font_size': 16, 'font_weight': 'bold', 'horizontal_align': 'left',
                 'vertical_align': 'top', 'italic': True, 'underline': True, 'line_through': False,
                 'fill_opacity': 24, 'border_opacity': 90},
                {'id': 'target', 'type': 'shape', 'shape': 'rect', 'x': 300, 'y': 0, 'width': 120, 'height': 80,
                 'text': 'End'},
                {'id': 'note', 'type': 'text', 'x': 0, 'y': 140, 'width': 240, 'height': 30,
                 'text': 'Footnote', 'font_size': 12, 'font_weight': 'bold', 'horizontal_align': 'right',
                 'vertical_align': 'bottom'},
            ],
            'connections': [
                {'id': 'edge', 'start_id': 'card', 'end_id': 'target', 'border_width': 'medium',
                 'border_opacity': 80, 'start_arrow': 'line_arrow', 'end_arrow': 'line_arrow'},
            ],
        }
        raw = compile_diagram(spec)
        nodes = {n['id']: n for n in raw['nodes']}
        self.assertEqual(nodes['card']['text']['font_weight'], 'bold')
        self.assertEqual(nodes['card']['text']['horizontal_align'], 'left')
        self.assertEqual(nodes['card']['text']['vertical_align'], 'top')
        self.assertTrue(nodes['card']['text']['italic'])
        self.assertTrue(nodes['card']['text']['underline'])
        self.assertFalse(nodes['card']['text']['line_through'])
        self.assertEqual(nodes['card']['style']['fill_opacity'], 24)
        self.assertEqual(nodes['card']['style']['border_opacity'], 90)
        self.assertEqual(nodes['note']['text']['font_weight'], 'bold')
        self.assertEqual(nodes['note']['text']['horizontal_align'], 'right')
        self.assertEqual(nodes['note']['text']['vertical_align'], 'bottom')
        self.assertEqual(nodes['edge']['style']['border_width'], 'medium')
        self.assertEqual(nodes['edge']['style']['border_opacity'], 80)

    def test_opaque_styled_manifest_passes_append_validation(self):
        from whiteboard import validate_append_payload
        spec = {
            'nodes': [
                {'id': 'a', 'type': 'shape', 'shape': 'rect', 'x': 0, 'y': 0, 'width': 120, 'height': 60,
                 'text': 'A', 'font_weight': 'bold', 'horizontal_align': 'left', 'vertical_align': 'mid'},
                {'id': 'b', 'type': 'shape', 'shape': 'rect', 'x': 240, 'y': 0, 'width': 120, 'height': 60,
                 'text': 'B'},
                {'id': 't', 'type': 'text', 'x': 0, 'y': 90, 'width': 180, 'height': 30,
                 'text': 'Note', 'font_weight': 'bold', 'horizontal_align': 'right'},
            ],
            'connections': [
                {'id': 'c', 'start_id': 'a', 'end_id': 'b', 'border_width': 'bold',
                 'start_arrow': 'line_arrow', 'end_arrow': 'line_arrow'},
            ],
        }
        raw = compile_diagram(spec)
        self.assertEqual(validate_append_payload(raw), raw)

    def test_invalid_typography_opacity_and_connector_width_reject(self):
        bad_node_cases = [
            ({'font_weight': 'heavy'}, 'font_weight'),
            ({'horizontal_align': 'justify'}, 'horizontal_align'),
            ({'vertical_align': 'middle'}, 'vertical_align'),
            ({'italic': 1}, 'italic'),
            ({'underline': 'yes'}, 'underline'),
            ({'fill_opacity': -1}, 'fill_opacity'),
            ({'fill_opacity': 101}, 'fill_opacity'),
            ({'border_opacity': True}, 'border_opacity'),
        ]
        for extra, pattern in bad_node_cases:
            with self.subTest(extra=extra):
                spec = {'nodes': [dict(id='a', type='shape', x=0, y=0, width=100, height=60, **extra)]}
                with self.assertRaisesRegex(ValueError, pattern):
                    compile_diagram(spec)
        bad_conn_cases = [
            ({'border_width': 'huge'}, 'border_width'),
            ({'border_opacity': 150}, 'border_opacity'),
        ]
        for extra, pattern in bad_conn_cases:
            with self.subTest(extra=extra):
                spec = {
                    'nodes': [
                        {'id': 'a', 'type': 'shape', 'x': 0, 'y': 0, 'width': 100, 'height': 60},
                        {'id': 'b', 'type': 'shape', 'x': 200, 'y': 0, 'width': 100, 'height': 60},
                    ],
                    'connections': [dict(id='c', start_id='a', end_id='b', **extra)],
                }
                with self.assertRaisesRegex(ValueError, pattern):
                    compile_diagram(spec)


if __name__ == '__main__':
    unittest.main()


