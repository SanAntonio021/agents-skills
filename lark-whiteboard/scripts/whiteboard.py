"""Guarded CLI readback and background editor runner (Python standard library)."""
import argparse
import base64
import copy
from contextlib import contextmanager
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
import uuid
import zlib
import xml.etree.ElementTree as ET


class VerificationError(RuntimeError):
    pass


class NotReady(VerificationError):
    pass


class DeadlineExceeded(VerificationError):
    pass


def read_proxy_error_code(error):
    """Return the browser proxy's error code of an HTTPError and keep it on the error.

    The proxy answers {"error": "CODE", "code": "CODE", "message": ...}; a
    nested {"error": {"code": "CODE"}} body is accepted as well. The body
    can be read only once, so the parsed code is cached on the exception.
    """
    cached = getattr(error, 'proxy_error_code', None)
    if isinstance(cached, str):
        return cached
    try:
        body = json.loads(error.read(2048).decode('utf-8', errors='replace'))
    except Exception:
        return None
    if not isinstance(body, dict):
        return None
    for candidate in (body.get('code'), body.get('error')):
        if isinstance(candidate, dict):
            candidate = candidate.get('code')
        if isinstance(candidate, str) and re.fullmatch(r'[A-Z0-9_]{2,64}', candidate):
            error.proxy_error_code = candidate
            return candidate
    return None


def png_has_board_ink(data, rect, scale=1, min_ink=24):
    """Reject a white transition frame; image review is still required.

    Proxy screenshots use 8-bit RGB/RGBA PNG. Unsupported encodings fail closed.
    The crop is the observed board viewport, not the document's surrounding UI.
    Tiny label crops only need one visible pixel; whole-board frames need more.
    """
    if not data.startswith(b'\x89PNG\r\n\x1a\n'):
        return False
    compressed, offset, header = bytearray(), 8, None
    while offset + 12 <= len(data):
        size = struct.unpack('>I', data[offset:offset+4])[0]
        kind, body = data[offset+4:offset+8], data[offset+8:offset+8+size]
        if len(body) != size:
            return False
        if kind == b'IHDR':
            header = struct.unpack('>IIBBBBB', body)
        elif kind == b'IDAT':
            compressed.extend(body)
        elif kind == b'IEND':
            break
        offset += size + 12
    if not header:
        return False
    width, height, depth, color, compression, filtering, interlace = header
    if depth != 8 or color not in (2, 6) or any((compression, filtering, interlace)) or width * height > 20_000_000:
        return False
    channels = 3 if color == 2 else 4
    stride = width * channels
    decoder = zlib.decompressobj()
    pixels = decoder.decompress(bytes(compressed), (stride+1)*height+1)
    if len(pixels) != (stride+1)*height:
        return False
    left, top = max(0, int(rect['x']*scale)), max(0, int(rect['y']*scale))
    right = min(width, math.ceil((rect['x']+rect['width'])*scale))
    bottom = min(height, math.ceil((rect['y']+rect['height'])*scale))
    if left >= right or top >= bottom:
        return False
    previous, ink = bytearray(stride), 0
    for y in range(height):
        start = y*(stride+1)
        filter_type, row = pixels[start], bytearray(pixels[start+1:start+1+stride])
        if filter_type > 4:
            return False
        for i in range(stride):
            a = row[i-channels] if i >= channels else 0
            b = previous[i]
            c = previous[i-channels] if i >= channels else 0
            predictor = 0
            if filter_type == 1:
                predictor = a
            elif filter_type == 2:
                predictor = b
            elif filter_type == 3:
                predictor = (a+b)//2
            elif filter_type == 4:
                p = a+b-c
                predictor = min((a, b, c), key=lambda v: abs(p-v))
            row[i] = (row[i]+predictor) & 255
        if top <= y < bottom:
            for x in range(left, right):
                p = x*channels
                alpha = row[p+3] if channels == 4 else 255
                # Native canvas PNGs can retain partial alpha. Test the color
                # actually visible on the board's white background.
                visible_color = min(255 + (value-255)*alpha/255 for value in row[p:p+3])
                if visible_color < 220:
                    ink += 1
                    if ink >= min_ink:
                        return True
        previous = row
    return False


LINE_SHAPES = {'straight', 'polyline', 'curve', 'right_angled_polyline'}
STYLE_FIELDS = {'border_color', 'fill_color', 'text_color', 'border_style', 'border_width'}
CAPTION_PLACEMENTS = {'on_line': 0, 'above_line': 1, 'below_line': 2}
CAPTION_DEFAULT_RAW_FIELDS = {'text', 'angle', 'font_size', 'font_weight', 'horizontal_align', 'vertical_align',
                              'italic', 'line_through', 'underline', 'text_color', 'text_color_type',
                              'text_background_color_type', 'theme_text_background_color_code'}
ARROW_STYLES = {'none', 'line_arrow', 'triangle_arrow', 'empty_triangle_arrow', 'circle_arrow',
                'empty_circle_arrow', 'diamond_arrow', 'empty_diamond_arrow', 'single_arrow',
                'multi_arrow', 'exact_single_arrow', 'zero_or_single_arrow', 'single_or_multi_arrow',
                'zero_or_multi_arrow', 'x_arrow'}
ALIGN_MODES = {
    'align_left': ('x', 'min_edge'), 'align_right': ('x', 'max_edge'),
    'align_horizontal_center': ('x', 'center'), 'align_top': ('y', 'min_edge'),
    'align_bottom': ('y', 'max_edge'), 'align_vertical_center': ('y', 'center'),
    'distribute_horizontal': ('x', 'distribute'), 'distribute_vertical': ('y', 'distribute'),
}
ORDER_ACTIONS = {
    'bring_to_front': 'BringToFront', 'send_to_back': 'SendToBack',
    'bring_forward': 'BringForward', 'send_backward': 'SendBackward',
}
OPERATION_FIELDS = {
    'text': ({'id', 'text'}, set()), 'font': (set(), {'id', 'ids', 'font_size'}),
    'resize': ({'id', 'width', 'height'}, set()), 'move': ({'ids', 'dx', 'dy'}, set()),
    'arrow': ({'id', 'start', 'end'}, set()), 'caption': ({'id', 'text'}, set()),
    'caption_position': ({'id'}, {'position', 'placement'}),
    'caption_format': ({'id'}, {'font_size', 'width', 'auto_width'}),
    'line_type': ({'id', 'shape'}, set()), 'path': ({'id', 'points'}, set()),
    'curve_point': ({'id', 'point'}, {'mode', 'index'}), 'style': ({'id', 'style'}, set()),
    'anchors': ({'id'}, {'start', 'end'}), 'reconnect': ({'id'}, {'start_id', 'end_id'}),
    'connect': ({'start_id', 'end_id'}, {'template_id'}), 'group': ({'ids'}, set()),
    'ungroup': ({'id'}, set()), 'align_top': ({'ids'}, set()),
    'distribute_horizontal': ({'ids'}, set()), 'delete': ({'ids', 'delete_ids'}, set()),
    'undo': (set(), set()),
}
for _kind in ALIGN_MODES:
    OPERATION_FIELDS[_kind] = ({'ids'}, set())
for _kind in ORDER_ACTIONS:
    OPERATION_FIELDS[_kind] = ({'ids'}, set())


def safe_cli_error(payload):
    """Keep diagnostic fields, never request bodies, context, or credentials."""
    details = []
    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key.lower() in ('code','subtype','type','message','msg','hint') and isinstance(item, (str,int)):
                    text = str(item)
                    text = re.sub(r'https?://\S+', '[URL]', text)
                    text = re.sub(r'(?i)(bearer\s+|(?:access[_-]?token|refresh[_-]?token|secret|password|authorization|cookie)\s*[:=]\s*)[^\s,;]+', r'\1[REDACTED]', text)
                    details.append({key:text[:1000]})
                elif key.lower() in ('error','errors','details'):
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    visit(payload)
    return details


def validate_target(request):
    if not isinstance(request, dict) or not isinstance(request.get('document_url'), str):
        raise ValueError('Request requires a document_url string')
    u = urlparse(request['document_url'])
    host = u.hostname or ''
    if u.scheme != 'https' or u.username or u.password or u.port or not any(host == d or host.endswith('.' + d) for d in ('feishu.cn', 'larksuite.com')) or not re.fullmatch(r'/(docx|wiki)/[A-Za-z0-9]+/?', u.path) or u.query or u.fragment:
        raise ValueError('Expected a plain HTTPS Feishu/Lark Docx or Wiki URL')
    if not isinstance(request.get('whiteboard_token'), str) or not re.fullmatch(r'[A-Za-z0-9]+', request['whiteboard_token']):
        raise ValueError('Invalid whiteboard token')
    if not isinstance(request.get('operations', []), list):
        raise ValueError('operations must be a list')
    if 'capture_preview' in request and type(request['capture_preview']) is not bool:
        raise ValueError('capture_preview must be a boolean')
    for key in ('block_id', 'section_id'):
        if key in request and (not isinstance(request[key], str) or not re.fullmatch(r'[A-Za-z0-9]+', request[key])):
            raise ValueError('Invalid document block identifier')
    if 'docx_token' in request and (not isinstance(request['docx_token'], str) or not re.fullmatch(r'[A-Za-z0-9]+', request['docx_token'])):
        raise ValueError('Invalid Docx token')
    validate_request_operations(request)


def validate_document_identity(request, response):
    """Resolve only CLI-fetched document and exact embedded whiteboard identity."""
    document = response.get('data', {}).get('document', {})
    token = document.get('document_id')
    if response.get('ok') is not True or not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9]+', token):
        raise VerificationError('CLI fetch did not resolve a valid Docx document')
    route = urlparse(request['document_url']).path.strip('/').split('/')
    if route[0] == 'docx' and route[1] != token or request.get('docx_token', token) != token:
        raise VerificationError('CLI document identity differs from the requested Docx token')
    content = document.get('content')
    if not isinstance(content, str):
        raise VerificationError('CLI fetch omitted document content')
    try:
        root = ET.fromstring('<root>' + content + '</root>')
    except ET.ParseError:
        raise VerificationError('CLI document XML cannot be verified') from None
    matches = [node for node in root.iter('whiteboard') if node.get('token') == request['whiteboard_token']]
    if len(matches) != 1 or not re.fullmatch(r'[A-Za-z0-9]+', matches[0].get('id', '')):
        raise VerificationError('Target whiteboard is not unique in the resolved Docx')
    block = matches[0].get('id')
    if request.get('block_id', block) != block:
        raise VerificationError('Requested document block does not contain the target whiteboard')
    return {'docx_token': token, 'whiteboard_token': request['whiteboard_token'], 'block_id': block,
            'revision_id': document.get('revision_id')}


def validate_request_operations(request):
    """Validate the whole batch without reading or opening a board.

    Object-dependent facts are deliberately checked later against each saved
    state, so adding a caption then formatting it remains a valid batch.
    """
    if not isinstance(request, dict) or not isinstance(request.get('operations', []), list):
        raise VerificationError('operations must be a list')
    operations = request.get('operations', [])
    for index, op in enumerate(operations):
        validate_operation_parameters(op)
        if op['kind'] == 'undo' and (index == 0 or operations[index-1]['kind'] != 'delete'):
            raise VerificationError('Undo is only allowed immediately after a delete in the same request')


def validate_operation_parameters(op):
    if not isinstance(op, dict) or not isinstance(op.get('kind'), str) or op['kind'] not in OPERATION_FIELDS:
        raise VerificationError('Unsupported operation kind')
    kind = op['kind']
    required, optional = OPERATION_FIELDS[kind]
    if required - op.keys() or set(op) - required - optional - {'kind'}:
        raise VerificationError('Missing or unsupported parameter for ' + kind)
    def identifier(value):
        return isinstance(value, str) and bool(value.strip())
    for key in ('id', 'start_id', 'end_id', 'template_id'):
        if key in op and not identifier(op[key]):
            raise VerificationError('Object identifier must be a nonempty string')
    for key in ('ids', 'delete_ids'):
        if key in op and (not isinstance(op[key], list) or not op[key]
                          or any(not identifier(i) for i in op[key]) or len(set(op[key])) != len(op[key])):
            raise VerificationError('Object list must contain unique nonempty string IDs')
    minimum = {'group': 2, 'align_top': 2, 'distribute_horizontal': 3}.get(kind, 1)
    if kind in ALIGN_MODES:
        minimum = 3 if ALIGN_MODES[kind][1] == 'distribute' else 2
    if 'ids' in op and len(op['ids']) < minimum:
        raise VerificationError('Insufficient object selection for ' + kind)
    if kind in ('text', 'caption') and not isinstance(op['text'], str):
        raise VerificationError('Text must be a string')
    if kind == 'font':
        if ('id' in op) == ('ids' in op):
            raise VerificationError('Font requires exactly one of id or ids')
        if not finite_number(op.get('font_size')) or not 4 <= op['font_size'] <= 999:
            raise VerificationError('Font size must be a finite number in [4, 999]')
    if kind == 'resize' and not all(finite_number(op[k], True) for k in ('width', 'height')):
        raise VerificationError('Dimensions must be positive and finite')
    if kind == 'move' and not all(finite_number(op[k]) for k in ('dx', 'dy')):
        raise VerificationError('Movement must use finite numbers')
    if kind == 'arrow' and any(not isinstance(op[k], str) or op[k] not in ARROW_STYLES for k in ('start', 'end')):
        raise VerificationError('Unsupported arrow style')
    if kind in ('caption_position', 'caption_format'):
        # Reuse parameter validation without assuming the target already has a
        # caption: a preceding operation may create it.
        validate_caption_operation({'kind': 'connector', 'caption_texts': [''], 'caption_position_type': 0}, op)
    if kind == 'line_type' and (not isinstance(op['shape'], str) or op['shape'] not in LINE_SHAPES):
        raise VerificationError('Unsupported line type')
    if kind == 'path' and (not isinstance(op['points'], list) or not op['points'] or not all(valid_point(p) for p in op['points'])):
        raise VerificationError('Path points must be finite canvas x/y coordinates')
    if kind == 'curve_point':
        if not valid_point(op['point']):
            raise VerificationError('Curve point must be finite canvas x/y coordinates')
        if 'mode' in op and (not isinstance(op['mode'], str) or op['mode'] not in ('segment', 'turning')):
            raise VerificationError('Unsupported curve handle mode')
        if 'index' in op and (type(op['index']) is not int or op['index'] < 0):
            raise VerificationError('Curve handle index must be a nonnegative integer')
    if kind == 'style':
        validate_style(op['style'])
    if kind == 'anchors':
        if not {'start', 'end'} & op.keys():
            raise VerificationError('Anchor operation requires start or end')
        for side in ('start', 'end'):
            if side in op:
                anchor = op[side]
                if (not isinstance(anchor, dict) or set(anchor) != {'snap_to', 'position'}
                        or anchor['snap_to'] not in ('top', 'right', 'bottom', 'left')
                        or not valid_point(anchor['position']) or not all(0 <= v <= 1 for v in anchor['position'].values())):
                    raise VerificationError('Anchor needs a supported edge and position in [0, 1]')
                x, y = anchor['position']['x'], anchor['position']['y']
                if not {'top': y == 0, 'right': x == 1, 'bottom': y == 1, 'left': x == 0}[anchor['snap_to']]:
                    raise VerificationError('Anchor must lie on its specified edge')
    if kind == 'reconnect' and not {'start_id', 'end_id'} & op.keys():
        raise VerificationError('Reconnect requires a start_id or end_id')
    if kind in ('connect', 'reconnect') and 'start_id' in op and 'end_id' in op and op['start_id'] == op['end_id']:
        raise VerificationError('Self connection is not supported')
    if kind == 'delete' and not set(op['ids']) <= set(op['delete_ids']):
        raise VerificationError('Deletion set must include every selected object')


def projection(raw):
    nodes = raw['nodes']
    parents = {child: n['id'] for n in nodes for child in n.get('children', [])}
    result = []
    for n in nodes:
        kind = {'composite_shape': 'shape', 'text_shape': 'text', 'connector': 'connector', 'group': 'group'}.get(n.get('type'), 'other')
        v = dict(id=n['id'], kind=kind, **{k: n.get(k, 0) for k in ('x', 'y', 'width', 'height')})
        if isinstance(n.get('z_index'), int) and not isinstance(n.get('z_index'), bool):
            v['z_index'] = n['z_index']
        v['style'] = {k: value.lower() if k.endswith('_color') else value for k, value in n.get('style', {}).items() if k in STYLE_FIELDS}
        if 'text' in n:
            v.update(text=n['text'].get('text', ''), font_size=n['text'].get('font_size', 0))
            if 'text_color' in n['text']:
                v['style']['text_color'] = n['text']['text_color'].lower()
        if kind == 'shape':
            v['shape'] = n.get('composite_shape', {}).get('type', '')
        if kind == 'connector':
            c = n['connector']
            for side in ('start', 'end'):
                endpoint = c.get(side + '_object') or c.get(side, {}).get('attached_object', {})
                v[side + '_id'] = endpoint.get('id', '')
                if endpoint.get('position'):
                    v[side + '_anchor'] = {k:endpoint[k] for k in ('snap_to','position')}
                v[side + '_arrow'] = c.get(side, {}).get('arrow_style', 'none')
            caption_texts = [t.get('text', '') for t in c.get('captions', {}).get('data', [])]
            if caption_texts and 'text_color' in c['captions']['data'][0]:
                v['style']['text_color'] = c['captions']['data'][0]['text_color'].lower()
            v['points'] = [{'x': n.get('x', 0) + p['x'], 'y': n.get('y', 0) + p['y']}
                           for p in c.get('turning_points', [])]
            v.update(shape=c.get('shape', ''), caption='\n'.join(caption_texts), caption_texts=caption_texts,
                     caption_position=c.get('caption_position', 0.5) if caption_texts else None,
                     caption_position_type=c.get('caption_position_type', 0) if caption_texts else None,
                     caption_auto_direction=c.get('caption_auto_direction', False),
                     caption_font_size=c['captions']['data'][0].get('font_size') if caption_texts else None)
            # CLI raw omits the native caption textBoxWidth and sizeMode. Leave
            # them unknown; save verification uses a fresh native page readback.
        if kind == 'group':
            v['children'] = sorted(n.get('children', []))
        if n['id'] in parents:
            v['parent_id'] = parents[n['id']]
        result.append(v)
    return sorted(result, key=lambda n: n['id'])


def caption_position_equivalent(a, b):
    if a is None or b is None:
        return a is None and b is None
    return (isinstance(a, (int, float)) and not isinstance(a, bool)
            and isinstance(b, (int, float)) and not isinstance(b, bool)
            and math.isfinite(a) and math.isfinite(b) and abs(a-b) <= 1e-6)


def caption_raw_font_equivalent(raw_value, native_value):
    # CLI serializes this field as an integer, while the native saved label can
    # retain a fraction. Fresh-page verification still compares the full value.
    return (caption_position_equivalent(raw_value, native_value)
            or type(raw_value) is int and finite_number(native_value)
            and raw_value == math.trunc(native_value))


def point_equivalent(a, b):
    return (valid_point(a) and valid_point(b)
            and all(abs(a[k] - b[k]) <= 1e-3 for k in ('x', 'y')))


def points_equivalent(a, b):
    return (isinstance(a, list) and isinstance(b, list) and len(a) == len(b)
            and all(point_equivalent(x, y) for x, y in zip(a, b)))


def equivalent(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and not isinstance(a, bool) and isinstance(b, (int, float)) and not isinstance(b, bool):
        return math.isfinite(a) and math.isfinite(b) and abs(a-b) < 0.02
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(
            caption_position_equivalent(a[k], b[k]) if k in ('caption_position', 'caption_font_size', 'caption_width')
            else type(a[k]) is type(b[k]) and a[k] == b[k] if k == 'caption_size_mode'
            else points_equivalent(a[k], b[k]) if k == 'points' else equivalent(a[k], b[k])
            for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(equivalent(x, y) for x, y in zip(a, b))
    return a == b


def differences(before, after):
    a, b = ({n['id']: n for n in nodes} for nodes in (before, after))
    return dict(added=sorted(b.keys()-a.keys()), removed=sorted(a.keys()-b.keys()), changed=sorted(k for k in a.keys() & b.keys() if not equivalent(a[k], b[k])))


def deletion_layer_projection(before, after, op):
    """Show a deletion result with its surviving siblings on their previous layers.

    The page projection carries native layer indices. Deleting an object makes
    the editor re-rank that object's surviving siblings to dense indices in
    unchanged order, the same compaction the saved raw shows. Only that exact
    re-ranking is neutralized; any other layer change stays visible to the
    scope comparison.
    """
    if op['kind'] != 'delete':
        return after
    a, b = ({n['id']: n for n in nodes} for nodes in (before, after))
    previous = {}
    for parent in {a[i].get('parent_id', '') for i in a.keys() - b.keys()}:
        siblings = [i for i in a if a[i].get('parent_id', '') == parent]
        survivors = [i for i in siblings if i in b]
        if not any(a[i].get('z_index') != b[i].get('z_index') for i in survivors):
            continue
        if any(type(a[i].get('z_index')) is not int or a[i]['z_index'] < 0 for i in siblings):
            raise VerificationError('Deletion layer normalization requires integer sibling indices')
        if len({a[i]['z_index'] for i in siblings}) != len(siblings):
            raise VerificationError('Deletion layer normalization requires unique sibling indices')
        ordered = sorted(survivors, key=lambda i: a[i]['z_index'])
        if any(type(b[i].get('z_index')) is not int or b[i]['z_index'] != rank for rank, i in enumerate(ordered)):
            raise VerificationError('Deletion changed surviving sibling stacking order')
        previous.update((i, a[i]['z_index']) for i in survivors)
    return [dict(n, z_index=previous[n['id']]) if n['id'] in previous else n for n in after]


def check_scope(before, after, op, *, from_raw=False, group_evidence=None, arrangement_evidence=None):
    if len({n['id'] for n in before}) != len(before) or len({n['id'] for n in after}) != len(after):
        raise VerificationError('Local edit requires unique object IDs')
    after = deletion_layer_projection(before, after, op)
    delta = differences(before, after)
    ids = set(op.get('ids', [])) | ({op['id']} if 'id' in op else set())
    lookup = {n['id']: n for n in before}
    for ident in list(ids):
        ids.update(lookup.get(ident, {}).get('children', []))
    allowed = ids | {n['id'] for n in before if n.get('start_id') in ids or n.get('end_id') in ids}
    if op['kind'] in ('caption', 'caption_position', 'caption_format', 'style', 'reconnect', 'line_type', 'path', 'curve_point'):
        if len(lookup) != len(before) or len({n['id'] for n in after}) != len(after):
            raise VerificationError('Local edit requires unique object IDs')
        allowed = {op.get('id')}
    if op['kind'] in ORDER_ACTIONS:
        def without_layer(nodes):
            return [{k: v for k, v in n.items() if k != 'z_index'} for n in nodes]
        delta = differences(without_layer(before), without_layer(after))
        allowed = set(ids)
    allowed.update(check_group_bounds(before, after, op, group_evidence=group_evidence))
    if op['kind'] == 'connect':
        if len(delta['added']) != 1 or delta['removed'] or delta['changed']:
            raise VerificationError('Connect must add exactly one line and preserve all existing objects')
    elif op['kind'] == 'group':
        allowed.update(delta['added'])
        if len(delta['added']) != 1 or delta['removed']:
            raise VerificationError('Unexpected group membership change')
    elif op['kind'] == 'ungroup':
        if delta['added'] or set(delta['removed']) != {op['id']}:
            raise VerificationError('Unexpected ungroup membership change')
    elif op['kind'] == 'delete':
        if delta['added'] or set(delta['removed']) != set(op['delete_ids']):
            raise VerificationError('Deletion did not match the explicit deletion set')
    elif delta['added'] or delta['removed']:
        raise VerificationError('Unexpected object creation/removal')
    if set(delta['changed']) - allowed:
        raise VerificationError('An unrelated object changed')
    check_intent(before, after, op, delta, from_raw=from_raw, arrangement_evidence=arrangement_evidence)
    return delta


def validate_caption_operation(node, op):
    if not node or node.get('kind') != 'connector':
        raise VerificationError('Caption operation requires an existing connector')
    texts = node.get('caption_texts')
    if not isinstance(texts, list) or any(not isinstance(t, str) for t in texts):
        raise VerificationError('Connector caption data must contain strings')
    if len(texts) > 1:
        raise VerificationError('Multiple connector captions cannot be safely edited by the native editor')
    if op['kind'] == 'caption':
        if not isinstance(op.get('text'), str):
            raise VerificationError('Caption text must be a string')
    elif op['kind'] == 'caption_format':
        if len(texts) != 1:
            raise VerificationError('Caption format requires one caption')
        if set(op) - {'kind', 'id', 'font_size', 'width', 'auto_width'}:
            raise VerificationError('Unsupported caption format parameter')
        if not {'font_size', 'width', 'auto_width'} & op.keys():
            raise VerificationError('Caption format requires font_size, width or auto_width')
        if 'font_size' in op and (not finite_number(op['font_size']) or not 4 <= op['font_size'] <= 999):
            raise VerificationError('Caption font size must be a finite number in [4, 999]')
        if 'width' in op and (not finite_number(op['width']) or op['width'] < 10):
            raise VerificationError('Caption width must be a finite number at least 10')
        if 'auto_width' in op and op['auto_width'] is not True:
            raise VerificationError('auto_width must be true')
        if 'width' in op and 'auto_width' in op:
            raise VerificationError('width and auto_width are mutually exclusive')
    else:
        position = op.get('position')
        if len(texts) != 1 or type(node.get('caption_position_type')) is not int or node['caption_position_type'] not in CAPTION_PLACEMENTS.values():
            raise VerificationError('Caption position requires one caption with a supported position type')
        if 'position' not in op and 'placement' not in op or 'point' in op:
            raise VerificationError('Caption position requires position or placement')
        if 'position' in op and (not isinstance(position, (int, float)) or isinstance(position, bool)
                                or not math.isfinite(position) or not 0 <= position <= 1):
            raise VerificationError('Caption position must be a finite number in [0, 1]')
        if 'placement' in op and (not isinstance(op['placement'], str) or op['placement'] not in CAPTION_PLACEMENTS):
            raise VerificationError('Unsupported caption placement')


def validate_style(style):
    if not isinstance(style, dict) or not style or set(style) - STYLE_FIELDS:
        raise VerificationError('Style must specify supported nonempty fields')
    for key, value in style.items():
        if key.endswith('_color') and (not isinstance(value, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', value)):
            raise VerificationError('Style colors must be #RRGGBB')
        if key == 'border_style' and value not in ('solid', 'dash', 'dot'):
            raise VerificationError('Unsupported border style')
        if key == 'border_width' and value not in ('extra_narrow', 'narrow', 'medium', 'bold'):
            raise VerificationError('Unsupported border width')


# Largest bounding-box drift accepted for a connector bound to a module whose
# text was edited; float32 spacing near canvas coordinate 1000 is about 6e-5.
TEXT_CONNECTOR_ROUNDOFF = 1e-4


def finite_number(value, positive=False):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and (not positive or value > 0))


def valid_point(point):
    return isinstance(point, dict) and set(point) == {'x', 'y'} and all(finite_number(point[k]) for k in point)


def validate_arrangement_bounds(op, bounds):
    geometry = {'x', 'y', 'width', 'height'}
    for ident in op['ids']:
        box = bounds.get(ident) if isinstance(bounds, dict) else None
        if (not isinstance(box, dict) or set(box) != geometry
                or not all(finite_number(box[k], k in ('width', 'height')) for k in geometry)):
            raise VerificationError('Native arrangement bounds are missing or invalid: ' + ident)
    return {ident:bounds[ident] for ident in op['ids']}


def curve_handle(node, op, *, from_raw=False):
    if not node or node.get('kind') != 'connector' or node.get('shape') != 'curve':
        raise VerificationError('Curve point edit requires a native curve')
    if not valid_point(op.get('point')):
        raise VerificationError('Curve point must be finite canvas x/y coordinates')
    points = node.get('points')
    if not isinstance(points, list) or not all(valid_point(p) for p in points):
        raise VerificationError('Curve point data is invalid')
    if not from_raw and (len(points) < 2 or (len(points)-2) % 3):
        raise VerificationError('Native curve point topology is invalid')
    turning_count = len(points) if from_raw else (len(points)-2)//3
    mode = op.get('mode', 'turning' if turning_count else 'segment')
    index = op.get('index', 0)
    if mode not in ('segment', 'turning') or type(index) is not int or index < 0:
        raise VerificationError('Curve handle requires segment/turning and a nonnegative integer index')
    if index >= turning_count + (mode == 'segment'):
        raise VerificationError('Curve handle index is not available')
    return mode, index


def validate_local_operation(nodes, op):
    """Reject unsupported parameters before invoking a mutating editor command."""
    validate_operation_parameters(op)
    lookup = {n['id']: n for n in nodes}
    if len(lookup) != len(nodes):
        raise VerificationError('Local edit requires unique object IDs')
    kind = op['kind']
    node = lookup.get(op.get('id'))
    reject_nested_groups(nodes, op)
    affected = operation_target_ids(nodes, op)
    for ident in affected:
        target = lookup.get(ident)
        if target is None:
            raise VerificationError('Requested object does not exist: ' + ident)
        current, visited = target, set()
        while current is not None:
            if current['id'] in visited:
                raise VerificationError('Cyclic group membership is not supported')
            visited.add(current['id'])
            if current.get('locked') is True:
                raise VerificationError('Requested object or affected group member is locked')
            current = lookup.get(current.get('parent_id'))
    if kind in ('caption', 'caption_position', 'caption_format'):
        validate_caption_operation(node, op)
    elif kind == 'curve_point':
        curve_handle(node, op)
    elif kind in ('text', 'font', 'resize'):
        targets = [lookup.get(i) for i in op.get('ids', [])] if kind == 'font' and 'ids' in op else [node]
        if any(t is None or t.get('kind') not in ('shape', 'text') for t in targets):
            raise VerificationError('Text or size edit requires a native shape or text shape')
        if kind == 'text' and not isinstance(op.get('text'), str):
            raise VerificationError('Text must be a string')
        if kind == 'text' and node.get('kind') == 'text' and op.get('text') == '':
            raise VerificationError('Clearing an independent text shape is not verified and is refused before the native input call')
        if kind == 'font' and not finite_number(op.get('font_size'), True):
            raise VerificationError('Font size must be positive and finite')
        if kind == 'resize' and not all(finite_number(op.get(k), True) for k in ('width', 'height')):
            raise VerificationError('Dimensions must be positive and finite')
    elif kind == 'style':
        validate_style(op.get('style'))
        if not node or node.get('kind') not in ('shape', 'text', 'connector'):
            raise VerificationError('Style edit requires a native shape, text shape or connector')
        if node['kind'] == 'connector' and ('fill_color' in op['style'] or
                'text_color' in op['style'] and not node.get('caption_texts')):
            raise VerificationError('Connector has no fill or no caption to recolor')
        if node['kind'] == 'text' and set(op['style']) != {'text_color'}:
            raise VerificationError('Independent text style supports text_color only')
    elif kind in ('arrow', 'anchors'):
        if not node or node.get('kind') != 'connector':
            raise VerificationError('Line edit requires an existing connector')
        if kind == 'anchors':
            for side in ('start', 'end'):
                endpoint = lookup.get(node.get(side + '_id'))
                if not endpoint or endpoint.get('kind') != 'shape':
                    raise VerificationError('Anchor refresh requires both endpoints bound to existing native shapes')
    elif kind in ('line_type', 'path', 'reconnect'):
        if not node or node.get('kind') != 'connector':
            raise VerificationError('Line edit requires an existing connector')
        if kind == 'line_type' and (not isinstance(op.get('shape'), str) or op['shape'] not in LINE_SHAPES):
            raise VerificationError('Unsupported line type')
        if kind == 'path':
            points = op.get('points')
            if not isinstance(points, list) or not all(valid_point(p) for p in points):
                raise VerificationError('Path points must be finite canvas x/y coordinates')
            if node.get('shape') not in ('polyline', 'right_angled_polyline', 'curve'):
                raise VerificationError('Path requires a polyline or curve')
            if node['shape'] == 'curve' and len(points) != 2:
                raise VerificationError('A curve path requires two control points')
            if node['shape'] == 'curve' and not all(node.get(side + '_id') for side in ('start', 'end')):
                raise VerificationError('Curve control edits require both endpoints to be bound')
        if kind == 'reconnect':
            sides = [side for side in ('start', 'end') if side + '_id' in op]
            if not sides:
                raise VerificationError('Reconnect requires a start_id or end_id')
            for side in sides:
                target = lookup.get(op[side + '_id'])
                if not target or target.get('kind') != 'shape':
                    raise VerificationError('Reconnect endpoint requires an existing native shape')
            start = op.get('start_id', node.get('start_id'))
            end = op.get('end_id', node.get('end_id'))
            if start and start == end:
                raise VerificationError('Self connection is not supported')
    elif kind == 'connect':
        for side in ('start', 'end'):
            target = lookup.get(op.get(side + '_id'))
            if not target or target.get('kind') != 'shape':
                raise VerificationError('Connection endpoint requires an existing native shape')
        if op['start_id'] == op['end_id']:
            raise VerificationError('Self connection is not supported')
        if op.get('template_id') and lookup.get(op['template_id'], {}).get('kind') != 'connector':
            raise VerificationError('Connection template requires an existing connector')
    elif kind in ALIGN_MODES:
        if any(lookup[i].get('kind') != 'shape' for i in op['ids']):
            raise VerificationError('Alignment and distribution require native shapes')
    elif kind in ORDER_ACTIONS:
        if any(lookup[i].get('kind') not in ('shape', 'text', 'connector', 'group') for i in op['ids']):
            raise VerificationError('Layer order requires supported native objects')
    elif kind == 'move':
        if any(lookup[i].get('kind') not in ('shape', 'text', 'connector', 'group') for i in op['ids']):
            raise VerificationError('Movement requires supported native objects')
        moving = set(op['ids'])
        for ident in op['ids']:
            moving.update(lookup[ident].get('children', []))
        for ident in moving:
            target = lookup[ident]
            if target.get('kind') == 'connector' and any(target.get(side + '_id')
                    and target[side + '_id'] not in moving for side in ('start', 'end')):
                raise VerificationError('A bound connector can move uniformly only with all its bound shapes')
    elif kind == 'ungroup':
        if not node or node.get('kind') != 'group' or not node.get('children'):
            raise VerificationError('Ungroup requires an existing native group')
    elif kind == 'group':
        if any(lookup[i].get('kind') not in ('shape', 'text', 'connector') for i in op['ids']):
            raise VerificationError('Grouping requires supported ungrouped native objects')
        selected = set(op['ids'])
        for ident in selected:
            member = lookup[ident]
            if member.get('kind') == 'connector' and any(member.get(side + '_id')
                    and member[side + '_id'] not in selected for side in ('start', 'end')):
                raise VerificationError('Grouping a bound connector requires all its bound endpoints in the selection')
    elif kind == 'delete':
        expected = set(op['ids'])
        for ident in list(expected):
            expected.update(lookup[ident].get('children', []))
        expected.update(n['id'] for n in nodes if n.get('kind') == 'connector'
                        and (n.get('start_id') in expected or n.get('end_id') in expected))
        if expected != set(op['delete_ids']):
            raise VerificationError('Deletion scope must exactly match selected objects, children and bound lines')
        for ident in expected:
            parent = lookup[ident].get('parent_id')
            if parent and parent not in expected:
                raise VerificationError('Deletion would remove a member from a retained group')


def check_intent(before, after, op, delta=None, *, from_raw=False, arrangement_evidence=None):
    """Verify requested outcomes, rather than treating absence of damage as success."""
    a, b = ({n['id']: n for n in nodes} for nodes in (before, after))
    kind = op['kind']
    ident = op.get('id')
    def require(condition):
        if not condition:
            raise VerificationError('Requested operation postcondition failed: ' + kind)
    for node_id in a.keys() & b.keys():
        old_node, new_node = a[node_id], b[node_id]
        if old_node.get('kind') != 'connector':
            continue
        owned = set()
        if node_id == ident and kind == 'caption_format':
            if 'font_size' in op:
                owned.add('caption_font_size')
            if 'width' in op or 'auto_width' in op:
                owned.update(('caption_width', 'caption_size_mode'))
        elif node_id == ident and kind == 'caption' and (not op.get('text') or not old_node.get('caption_texts')):
            owned.update(('caption_font_size', 'caption_width', 'caption_size_mode'))
        for field in {'caption_font_size', 'caption_width', 'caption_size_mode'} - owned:
            require(equivalent({field: old_node.get(field)}, {field: new_node.get(field)}))
    for field, operation, parameter in [('text','text','text'), ('shape','line_type','shape')]:
        if kind == operation:
            require(ident in b and equivalent(b[ident].get(field), op[parameter]))
    if kind == 'text':
        require(isinstance(op.get('text'), str))
    if kind == 'font':
        require(finite_number(op.get('font_size'), True))
        font_targets = op['ids'] if 'ids' in op else [ident]
        require(all(i in b and caption_position_equivalent(b[i].get('font_size'), op['font_size'])
                    for i in font_targets))
    if kind in ('text', 'font'):
        validate_local_operation(before, op)
        targets = op['ids'] if kind == 'font' and 'ids' in op else [ident]
        for target_id in targets:
            require(target_id in b)
            old, new = a[target_id], b[target_id]
            editable = {'text' if kind == 'text' else 'font_size'}
            if old['kind'] == 'text':
                editable.add('height')
                require(finite_number(new.get('height'), True))
            require(equivalent({k:v for k,v in old.items() if k not in editable},
                               {k:v for k,v in new.items() if k not in editable}))
            for field in {'x', 'y', 'width', 'height'} - editable:
                require(finite_number(old.get(field)) and finite_number(new.get(field))
                        and abs(old[field] - new[field]) <= 1e-3)
            if kind == 'text':
                require(caption_position_equivalent(old.get('font_size'), new.get('font_size')))
    if kind == 'line_type':
        require(isinstance(op.get('shape'), str) and op['shape'] in LINE_SHAPES and a.get(ident, {}).get('kind') == 'connector')
        require(all(equivalent(b[ident].get(k), a[ident].get(k)) for k in ('start_id', 'end_id', 'start_anchor', 'end_anchor')))
    if kind == 'path':
        validate_local_operation(before, op)
        require(ident in b and b[ident].get('kind') == 'connector')
        # CLI raw omits the curve's endpoint control vectors. Native snapshots
        # must still verify them, including after closing and reopening the page.
        if not (from_raw and a[ident].get('shape') == 'curve'):
            require(points_equivalent(b[ident].get('points'), op['points']))
        editable = {'points', 'x', 'y', 'width', 'height'}
        require(equivalent({k:v for k,v in a[ident].items() if k not in editable},
                           {k:v for k,v in b[ident].items() if k not in editable}))
    if kind == 'curve_point':
        mode, index = curve_handle(a.get(ident), op, from_raw=from_raw)
        require(ident in b)
        old, new = a[ident], b[ident]
        points = new.get('points')
        require(isinstance(points, list) and len(points) == len(old['points']) + ((1 if from_raw else 3) if mode == 'segment' else 0))
        wanted = list(old['points'] if from_raw else old['points'][2::3])
        if mode == 'segment':
            wanted.insert(index, op['point'])
        else:
            wanted[index] = op['point']
        require(points_equivalent(points if from_raw else points[2::3], wanted))
        editable = {'points', 'x', 'y', 'width', 'height'}
        require(equivalent({k:v for k,v in old.items() if k not in editable},
                           {k:v for k,v in new.items() if k not in editable}))
    if kind in ('caption', 'caption_position', 'caption_format'):
        validate_caption_operation(a.get(ident), op)
        require(ident in b and b[ident].get('kind') == 'connector')
        old, new = a[ident], b[ident]
        editable = set()
        if kind == 'caption':
            wanted = [op['text']] if op['text'] else []
            require(new.get('caption_texts') == wanted and new.get('caption') == '\n'.join(wanted))
            editable = {'caption', 'caption_texts'}
            if not wanted:
                require(new.get('caption_position') is None and new.get('caption_position_type') is None)
                require(all(new.get(k) is None for k in ('caption_font_size', 'caption_width', 'caption_size_mode')))
                editable.update(('caption_position', 'caption_position_type', 'caption_font_size', 'caption_width', 'caption_size_mode'))
            elif not old['caption_texts']:
                require(caption_position_equivalent(new.get('caption_position'), 0.5)
                        and type(new.get('caption_position_type')) is int and new['caption_position_type'] == 0)
                require(finite_number(new.get('caption_font_size')) and 4 <= new['caption_font_size'] <= 999)
                if 'caption_width' in new or 'caption_size_mode' in new:
                    require(caption_position_equivalent(new.get('caption_width'), -1)
                            and type(new.get('caption_size_mode')) is int and new['caption_size_mode'] == 0)
                editable.update(('caption_position', 'caption_position_type', 'caption_font_size', 'caption_width', 'caption_size_mode'))
        elif kind == 'caption_position':
            require(new.get('caption_texts') == old['caption_texts'])
            if 'position' in op:
                require(caption_position_equivalent(new.get('caption_position'), op['position']))
                editable.add('caption_position')
            if 'placement' in op:
                require(type(new.get('caption_position_type')) is int
                        and new['caption_position_type'] == CAPTION_PLACEMENTS[op['placement']])
                editable.add('caption_position_type')
        else:
            require(new.get('caption_texts') == old['caption_texts'])
            if 'font_size' in op:
                compare = caption_raw_font_equivalent if from_raw else caption_position_equivalent
                require(compare(new.get('caption_font_size'), op['font_size']))
                editable.add('caption_font_size')
            if 'width' in op or 'auto_width' in op:
                if not from_raw:
                    require(caption_position_equivalent(new.get('caption_width'), op.get('width', -1)))
                    require(type(new.get('caption_size_mode')) is int and new['caption_size_mode'] == (1 if 'width' in op else 0))
                editable.update(('caption_width', 'caption_size_mode'))
        old_rest = {k:v for k,v in old.items() if k not in editable}
        new_rest = {k:v for k,v in new.items() if k not in editable}
        if kind == 'caption' and (not wanted or not old['caption_texts']):
            old_rest['style'] = {k:v for k,v in old.get('style', {}).items() if k != 'text_color'}
            new_rest['style'] = {k:v for k,v in new.get('style', {}).items() if k != 'text_color'}
        require(equivalent(old_rest, new_rest))
    if kind == 'resize':
        require(all(finite_number(op.get(k), True) for k in ('width', 'height')))
        require(all(finite_number(b[ident].get(k)) and abs(b[ident][k] - op[k]) <= 1e-3 for k in ('width', 'height')))
        require(all(finite_number(b[ident].get(k)) and finite_number(a[ident].get(k))
                    and abs(b[ident][k] - a[ident][k]) <= 1e-3 for k in ('x', 'y')))
    if kind == 'move':
        moving = set(op['ids'])
        for node_id in op['ids']:
            moving.update(a[node_id].get('children', []))
        for node_id in moving:
            require(node_id in b and equivalent(b[node_id]['x'], a[node_id]['x'] + op['dx'])
                    and equivalent(b[node_id]['y'], a[node_id]['y'] + op['dy']))
            editable = {'x', 'y', 'points'} if a[node_id].get('kind') == 'connector' else {'x', 'y'}
            require(equivalent({k:v for k,v in a[node_id].items() if k not in editable},
                               {k:v for k,v in b[node_id].items() if k not in editable}))
            if a[node_id].get('kind') == 'connector' and ('points' in a[node_id] or 'points' in b[node_id]):
                require(points_equivalent(b[node_id].get('points'),
                                          [{'x': p['x']+op['dx'], 'y': p['y']+op['dy']} for p in a[node_id].get('points', [])]))
    if kind == 'arrow':
        require(b[ident]['start_arrow'] == op['start'] and b[ident]['end_arrow'] == op['end'])
    if kind == 'style':
        validate_style(op.get('style'))
        require(ident in a and ident in b)
        require(all(b[ident]['style'].get(k) == (v.lower() if k.endswith('_color') else v) for k,v in op['style'].items()))
    if kind == 'reconnect':
        require(ident in a and ident in b and a[ident].get('kind') == 'connector' and b[ident].get('kind') == 'connector')
        require(any(side + '_id' in op for side in ('start', 'end')))
        for side in ('start', 'end'):
            field = side + '_id'
            require(b[ident].get(field) == op.get(field, a[ident].get(field)))
            if field in op and not a[ident].get(field):
                wanted_anchor = {'snap_to': 'right' if side == 'start' else 'left',
                                 'position': {'x': 1 if side == 'start' else 0, 'y': 0.5}}
                require(equivalent(b[ident].get(side + '_anchor'), wanted_anchor))
            else:
                require(equivalent(b[ident].get(side + '_anchor'), a[ident].get(side + '_anchor')))
    if kind == 'anchors':
        require(all(equivalent(b[ident].get(side+'_anchor'),op[side]) for side in ('start','end') if side in op))
        require(all(b[ident].get(side+'_id') == a[ident].get(side+'_id') for side in ('start','end')))
    if kind == 'group':
        added = set(b) - set(a)
        require(len(added) == 1)
        group = b[next(iter(added))]
        require(group['kind'] == 'group' and set(group.get('children', [])) == set(op['ids']))
        require(all(b[i].get('parent_id') == group['id'] for i in op['ids']))
    if kind == 'connect':
        added = set(b) - set(a)
        require(len(added) == 1)
        line = b[next(iter(added))]
        require(line['kind'] == 'connector' and line['start_id'] == op['start_id'] and line['end_id'] == op['end_id'])
        if op.get('template_id'):
            template = a.get(op['template_id'])
            require(template is not None and template.get('kind') == 'connector')
            for field in ('style', 'shape', 'start_arrow', 'end_arrow', 'caption', 'caption_texts',
                          'caption_position', 'caption_position_type', 'caption_auto_direction',
                          'caption_font_size', 'caption_width', 'caption_size_mode'):
                if field in template:
                    require(equivalent({field: line.get(field)}, {field: template[field]}))
    if kind == 'ungroup':
        require(ident not in b and all(i in b and not b[i].get('parent_id') for i in a[ident].get('children', [])))
    if kind in ALIGN_MODES:
        require(all(i in a and i in b for i in op['ids']))
        geometry = ('x', 'y', 'width', 'height')
        if arrangement_evidence is None:
            require(not any(a[i].get('angle', 0) or b[i].get('angle', 0) for i in op['ids']))
            left = validate_arrangement_bounds(op, {i:{k:a[i][k] for k in geometry} for i in op['ids']})
            right = validate_arrangement_bounds(op, {i:{k:b[i][k] for k in geometry} for i in op['ids']})
            order = op['ids']
        else:
            require(isinstance(arrangement_evidence, dict))
            left = validate_arrangement_bounds(op, arrangement_evidence.get('before'))
            right = validate_arrangement_bounds(op, arrangement_evidence.get('after'))
            order = arrangement_evidence.get('order')
            require(isinstance(order, list) and all(isinstance(i, str) for i in order)
                    and len(order) == len(op['ids']) and set(order) == set(op['ids']))
        axis, mode = ALIGN_MODES[kind]
        size = 'width' if axis == 'x' else 'height'
        if mode == 'distribute':
            ordered = sorted(order, key=lambda i:left[i][axis])
            position = min(left[i][axis] for i in ordered)
            span = max(left[i][axis]+left[i][size] for i in ordered) - position
            gap = (span-sum(left[i][size] for i in ordered))/(len(ordered)-1)
            positions = {}
            for i in ordered:
                positions[i] = position
                position += left[i][size]+gap
        else:
            if mode == 'min_edge':
                target = min(left[i][axis] for i in op['ids'])
            elif mode == 'max_edge':
                target = max(left[i][axis]+left[i][size] for i in op['ids'])
            else:
                target = (min(left[i][axis] for i in op['ids'])
                          + max(left[i][axis]+left[i][size] for i in op['ids']))/2
            positions = {}
            for i in op['ids']:
                positions[i] = target - (left[i][size]/2 if mode == 'center' else (0 if mode == 'min_edge' else left[i][size]))
        for i in op['ids']:
            displacement = positions[i]-left[i][axis]
            require(equivalent(right[i][axis], positions[i])
                    and equivalent(b[i][axis], a[i][axis]+displacement)
                    and equivalent({k:v for k,v in left[i].items() if k != axis},
                                   {k:v for k,v in right[i].items() if k != axis})
                    and equivalent({k:v for k,v in a[i].items() if k != axis},
                                   {k:v for k,v in b[i].items() if k != axis}))
            if arrangement_evidence is not None and ('world_before' in arrangement_evidence or 'world_after' in arrangement_evidence):
                require(all(isinstance(arrangement_evidence.get(side), dict) for side in ('world_before', 'world_after')))
                worlds = [arrangement_evidence.get(side, {}).get(i) for side in ('world_before', 'world_after')]
                require(all(isinstance(w, dict) and set(w) == set(geometry)|{'angle'}
                            and all(finite_number(v) for v in w.values()) for w in worlds))
                old_world, new_world = worlds
                require(equivalent(new_world[axis], old_world[axis]+displacement)
                        and all(math.isclose(old_world[k], new_world[k], rel_tol=0, abs_tol=1e-6)
                                for k in old_world if k != axis))
    if kind in ORDER_ACTIONS:
        require(all(i in a and i in b for i in op['ids']))
        editable = {'z_index'}
        for i in op['ids']:
            require(equivalent({k:v for k,v in a[i].items() if k not in editable},
                               {k:v for k,v in b[i].items() if k not in editable}))
        require(not any(not finite_number(b[i].get('z_index')) for i in op['ids']))
        requested = list(op['ids'])
        action = ORDER_ACTIONS[kind]
        parents = raw_parent_ids(before)
        after_parents = raw_parent_ids(after)
        for i in requested:
            require(parents.get(i, '') == after_parents.get(i, ''))
        for parent in {parents.get(i, '') for i in requested}:
            siblings = sorted([i for i in a if parents.get(i, '') == parent],
                              key=lambda i:(a[i].get('z_index', 0), i))
            after_siblings = sorted([i for i in b if after_parents.get(i, '') == parent],
                                    key=lambda i:(b[i].get('z_index', 0), i))
            require(set(siblings) == set(after_siblings))
            # Unrequested siblings keep their mutual order.
            require([i for i in siblings if i not in requested]
                    == [i for i in after_siblings if i not in requested])
            if action in ('BringToFront', 'SendToBack'):
                others = [i for i in siblings if i not in requested]
                wanted = (others + requested) if action == 'BringToFront' else (requested + others)
                require(after_siblings == wanted)
            else:
                for i in requested:
                    old_pos, new_pos = siblings.index(i), after_siblings.index(i)
                    delta = 1 if action == 'BringForward' else -1
                    require(new_pos == old_pos + delta)
    if kind == 'delete':
        require(set(a) - set(b) == set(op['delete_ids']))


def operation_target_ids(nodes, op):
    """Objects a native operation can write, including temporary anchor refreshes."""
    lookup = {n['id']: n for n in nodes}
    ids = set(op.get('ids', [])) | ({op['id']} if 'id' in op else set())
    if op['kind'] in ('connect', 'reconnect'):
        ids.update(op[k] for k in ('start_id', 'end_id', 'template_id') if k in op)
    if op['kind'] == 'anchors':
        line = lookup.get(op.get('id'), {})
        ids.update(line.get(side + '_id') for side in ('start', 'end') if line.get(side + '_id'))
    pending = list(ids)
    while pending:
        for child in lookup.get(pending.pop(), {}).get('children', []):
            if child not in ids:
                ids.add(child)
                pending.append(child)
    if op['kind'] in ('move', 'resize', 'delete', 'anchors', 'reconnect', 'connect') or op['kind'] in ALIGN_MODES:
        ids.update(n['id'] for n in nodes if n.get('kind') == 'connector'
                   and (n.get('start_id') in ids or n.get('end_id') in ids))
    return ids


def reject_nested_groups(nodes, op):
    lookup = {n['id']: n for n in nodes}
    ids = set(op.get('ids', [])) | ({op['id']} if op.get('id') else set())
    if op['kind'] in ('connect', 'reconnect'):
        ids.update(op[k] for k in ('start_id', 'end_id', 'template_id') if k in op)
    member_operations = {'text', 'font', 'style', 'arrow', 'caption', 'caption_position', 'caption_format',
                         'line_type', 'path', 'curve_point', 'move', 'resize'}
    for ident in ids:
        if set(lookup.get(ident, {}).get('children', [])) & ids:
            raise VerificationError('A group and its member cannot be selected together')
    for ident in ids:
        n = lookup.get(ident, {})
        if n.get('parent_id'):
            parent = lookup.get(n['parent_id'])
            if (not parent or parent.get('kind') != 'group' or parent.get('parent_id')
                    or ident not in parent.get('children', []) or op['kind'] not in member_operations):
                raise VerificationError('Only supported edits inside one existing group are allowed')
            if any(lookup.get(child, {}).get('children') for child in parent.get('children', [])):
                raise VerificationError('Nested group operations are not supported')
        if n.get('children') and any(lookup.get(child, {}).get('children') for child in n['children']):
            raise VerificationError('Nested group operations are not supported')
        if op['kind'] == 'group' and n.get('children'):
            raise VerificationError('Creating nested groups is not supported')


def canonical_group_projection(nodes, bounds):
    """Derive only one-level group envelopes from native member bounds.

    The server's group rectangle is a cache, not member placement. No member or
    other group property is removed from either comparison.
    """
    result = copy.deepcopy(nodes)
    lookup = {n['id']: n for n in result}
    geometry = ('x', 'y', 'width', 'height')
    if not isinstance(bounds, dict):
        raise VerificationError('Native member bounds are required for group cache comparison')
    for group in result:
        if group.get('kind') != 'group':
            continue
        children = group.get('children', [])
        if (group.get('parent_id') or not children or any(i not in lookup or lookup[i].get('children')
                or not isinstance(bounds.get(i), dict)
                or not all(finite_number(bounds[i].get(k)) for k in geometry)
                or bounds[i]['width'] < 0 or bounds[i]['height'] < 0 for i in children)):
            raise VerificationError('Only complete one-level native group bounds can be derived')
        x, y = min(bounds[i]['x'] for i in children), min(bounds[i]['y'] for i in children)
        group.update(x=x, y=y,
                     width=max(bounds[i]['x']+bounds[i]['width'] for i in children)-x,
                     height=max(bounds[i]['y']+bounds[i]['height'] for i in children)-y)
    return result


def check_group_bounds(before, after, op, *, group_evidence=None):
    """Allow only the native derived envelope of an affected one-level group.

    Native getRectNode includes curve labels and arrow padding; base rectangles
    alone cannot prove their envelope. Runtime passes the before/after native child bounds. Pure
    shape-only checks may use their already axis-aligned base rectangles.
    """
    a, b = ({n['id']: n for n in nodes} for nodes in (before, after))
    if op['kind'] in ('group', 'ungroup', 'delete', 'undo'):
        return set()
    affected = operation_target_ids(before, op)
    parents = {a[i]['parent_id'] for i in affected if i in a and a[i].get('parent_id')}
    allowed = set()
    geometry = {'x', 'y', 'width', 'height'}
    for ident in parents:
        old, new = a.get(ident), b.get(ident)
        if (not old or not new or old.get('kind') != 'group' or old.get('parent_id')
                or not old.get('children') or any(i not in a or i not in b for i in old['children'])):
            raise VerificationError('Parent group identity or members changed during member editing')
        if not equivalent({k:v for k,v in old.items() if k not in geometry},
                          {k:v for k,v in new.items() if k not in geometry}):
            raise VerificationError('Parent group properties changed during member editing')
        children = old['children']
        if group_evidence is not None:
            if (not isinstance(group_evidence, dict) or not all(isinstance(group_evidence.get(side), dict) for side in ('before', 'after'))
                    or any(not isinstance(group_evidence[side].get(i), dict)
                           or not all(finite_number(group_evidence[side][i].get(k)) for k in geometry)
                           for side in ('before', 'after') for i in children)):
                raise VerificationError('Complete native group member bounds are required')
            bounds_before, bounds_after = group_evidence['before'], group_evidence['after']
            for child in set(children) - affected:
                if not all(caption_position_equivalent(bounds_before[child][k], bounds_after[child][k]) for k in geometry):
                    raise VerificationError('An unrequested group member visible bound changed')
        else:
            bounds_before, bounds_after = a, b
        changed = any(any(not caption_position_equivalent(bounds_before[i].get(k), bounds_after[i].get(k))
                          for k in geometry) for i in children)
        if not changed:
            if not all(caption_position_equivalent(old.get(k), new.get(k)) for k in geometry):
                raise VerificationError('Parent bounds changed without member geometry changing')
            continue
        if any(not all(finite_number(bounds_after[i].get(k)) for k in geometry) for i in children):
            raise VerificationError('Group member geometry must be finite')
        if group_evidence is None and any(a[i].get('kind') == 'connector' for i in children):
            raise VerificationError('Native visible bounds are required for group connector edits')
        x, y = min(bounds_after[i]['x'] for i in children), min(bounds_after[i]['y'] for i in children)
        expected = {'x': x, 'y': y,
                    'width': max(bounds_after[i]['x']+bounds_after[i]['width'] for i in children)-x,
                    'height': max(bounds_after[i]['y']+bounds_after[i]['height'] for i in children)-y}
        if not all(finite_number(new.get(k)) and abs(new[k]-expected[k]) <= 1e-3 for k in geometry):
            raise VerificationError('Parent group bounds do not match its actual member envelope')
        if any(not caption_position_equivalent(old.get(k), new.get(k)) for k in geometry):
            allowed.add(ident)
    return allowed


def raw_parent_ids(nodes):
    parents = {n['id']: n.get('parent_id', '') for n in nodes}
    for node in nodes:
        for child in node.get('children', []):
            parents[child] = node['id']
    return parents


def deletion_layer_normalization(before, after, op):
    """A native deletion compacts surviving siblings to dense layer indices.

    Isolated delete/immediate-undo raw evidence showed this exact compaction;
    ordinary edits have no permission to change any absolute layer index.
    """
    if op['kind'] != 'delete':
        return {}
    a, b = ({n['id']: n for n in raw['nodes']} for raw in (before, after))
    parents = raw_parent_ids(before['nodes'])
    removed = a.keys() - b.keys()
    changed = {}
    for parent in {parents[i] for i in removed}:
        siblings = [i for i in a if parents[i] == parent]
        survivors = [i for i in siblings if i in b]
        if not any(a[i].get('z_index') != b[i].get('z_index') for i in survivors):
            continue
        if any(type(a[i].get('z_index')) is not int or a[i]['z_index'] < 0 for i in siblings):
            raise VerificationError('Deletion layer normalization requires integer sibling indices')
        if len({a[i]['z_index'] for i in siblings}) != len(siblings):
            raise VerificationError('Deletion layer normalization requires unique sibling indices')
        ordered = sorted(survivors, key=lambda i:a[i]['z_index'])
        if any(type(b[i].get('z_index')) is not int or b[i]['z_index'] != rank for rank, i in enumerate(ordered)):
            raise VerificationError('Deletion changed surviving sibling stacking order')
        changed.update((i, {'id': i, 'normalization': 'delete_sibling_layer_compaction',
                            'before_z_index': a[i]['z_index'], 'after_z_index': b[i]['z_index']})
                       for i in survivors if a[i]['z_index'] != b[i]['z_index'])
    return changed


def group_layer_normalization(before, after, op):
    """Validate measured native group/ungroup sibling ordering and dense ranks."""
    kind = op['kind']
    if kind not in ('group', 'ungroup'):
        return {}
    a, b = ({n['id']: n for n in raw['nodes']} for raw in (before, after))
    parents, current_parents = raw_parent_ids(before['nodes']), raw_parent_ids(after['nodes'])
    roots = [i for i in a if not parents[i]]
    if any(type(a[i].get('z_index')) is not int or a[i]['z_index'] < 0 for i in roots):
        raise VerificationError('Grouping requires integer root layer indices')
    if len({a[i]['z_index'] for i in roots}) != len(roots):
        raise VerificationError('Grouping requires unique root layer indices')
    roots.sort(key=lambda i:a[i]['z_index'])
    expected = {}
    if kind == 'group':
        added = b.keys() - a.keys()
        if len(added) != 1 or not set(op['ids']) <= set(roots):
            raise VerificationError('Grouping requires ungrouped existing objects')
        group = next(iter(added))
        members = [i for i in roots if i in op['ids']]
        if b[group].get('type') != 'group' or set(b[group].get('children', [])) != set(members):
            raise VerificationError('Native group membership changed unexpectedly')
        if any(current_parents.get(i) != group for i in members):
            raise VerificationError('Native group did not preserve member parent identity')
        # The new group replaces the highest selected layer after the other
        # selected objects have been removed from the root sibling order.
        highest = members[-1]
        ordered = [group if i == highest else i for i in roots if i not in members or i == highest]
        expected.update((i, rank) for rank, i in enumerate(members))
    else:
        group = op['id']
        if group not in roots or a[group].get('type') != 'group' or group in b:
            raise VerificationError('Ungroup did not remove the requested root group')
        members = list(a[group].get('children', []))
        if not members or any(i not in a or i not in b or parents[i] != group for i in members):
            raise VerificationError('Ungroup changed the existing member identity set')
        if any(type(a[i].get('z_index')) is not int for i in members) or len({a[i]['z_index'] for i in members}) != len(members):
            raise VerificationError('Ungroup requires unique native member layer indices')
        members.sort(key=lambda i:a[i]['z_index'])
        if any(current_parents.get(i) for i in members):
            raise VerificationError('Ungroup did not release members at the root')
        ordered = [member for i in roots for member in (members if i == group else [i])]
    if set(ordered) != {i for i in b if not current_parents[i]}:
        raise VerificationError('Grouping changed unrelated root membership')
    expected.update((i, rank) for rank, i in enumerate(ordered))
    if any(type(b[i].get('z_index')) is not int or b[i]['z_index'] != rank for i, rank in expected.items()):
        raise VerificationError('Native grouping changed the measured sibling stacking order')
    return {i: {'id': i, 'normalization': kind + '_sibling_layer_reindex',
                'before_z_index': a[i]['z_index'], 'after_z_index': b[i]['z_index']}
            for i in expected if i in a and a[i]['z_index'] != b[i]['z_index']}


BOUND_TEXT_ZERO_HEIGHT_ROUNDOFF_LIMIT = 2e-5


def bound_text_zero_height_roundoff(ident, left, right, op, evidence):
    """Explain only the observed horizontal straight-line attachment rounding."""
    limit = BOUND_TEXT_ZERO_HEIGHT_ROUNDOFF_LIMIT
    if (op['kind'] not in ('text', 'caption') or not isinstance(evidence, dict)
            or left.get('type') != 'connector' or left.get('parent_id')
            or left.get('height') != 0 or not finite_number(right.get('height'))
            or not 0 < right['height'] < limit
            or left.get('angle', 0) != 0 or right.get('angle', 0) != 0
            or any(left.get(k) != right.get(k) for k in ('x', 'y', 'width'))):
        return None
    connector = left.get('connector', {})
    if connector.get('shape') != 'straight' or connector.get('turning_points') != []:
        return None
    before = {n['id']: n for n in evidence.get('native_before', [])}
    after = {n['id']: n for n in evidence.get('native_after', [])}
    line_before, line_after = before.get(ident, {}), after.get(ident, {})
    target = before.get(op.get('id'), {})
    bound_ids = [line_before.get(side + '_id') for side in ('start', 'end')]
    if (not all(bound_ids) or len(set(bound_ids)) != 2 or target.get('parent_id')
            or op['kind'] == 'text' and op.get('id') not in bound_ids
            or op['kind'] == 'caption' and op.get('id') != ident
            or any(line_before.get(k) != line_after.get(k) for k in
                   ('kind', 'shape', 'x', 'width', 'start_id', 'end_id', 'start_anchor', 'end_anchor', 'points'))
            or line_before.get('kind') != 'connector' or line_before.get('shape') != 'straight'
            or line_before.get('points') != [] or line_before.get('height') != 0
            or not finite_number(line_after.get('height')) or not 0 < line_after['height'] < limit):
        return None
    for bound in bound_ids:
        a, b = before.get(bound, {}), after.get(bound, {})
        if (a.get('kind') != 'shape' or a.get('parent_id')
                or any(not finite_number(a.get(k)) or a.get(k) != b.get(k) for k in ('x', 'y', 'width', 'height'))):
            return None
    ends_before = evidence.get('native_endpoints_before', {}).get(ident, {})
    ends_after = evidence.get('native_endpoints_after', {}).get(ident, {})
    binding_before = next((r for r in evidence.get('bindings_before', []) if r.get('id') == ident), {})
    binding_after = next((r for r in evidence.get('bindings_after', []) if r.get('id') == ident), {})
    if (set(ends_before) != {'start', 'end'} or set(ends_after) != {'start', 'end'}
            or not all(valid_point(v) for v in [*ends_before.values(), *ends_after.values()])
            or ends_before['start']['y'] != ends_before['end']['y']
            or binding_before.get('valid') is not True or binding_after.get('valid') is not True):
        return None
    maximum = 0
    for side in ('start', 'end'):
        a, b = binding_before.get(side, {}), binding_after.get(side, {})
        if (a.get('valid') is not True or b.get('valid') is not True
                or not all(valid_point(v.get(k)) for v in (a, b) for k in ('actual', 'expected'))
                or a['actual'] != ends_before[side] or b['actual'] != ends_after[side]
                or a['expected'] != b['expected']):
            return None
        for axis in ('x', 'y'):
            difference = abs(ends_before[side][axis] - ends_after[side][axis])
            if difference >= limit or abs(b['actual'][axis] - b['expected'][axis]) > 1e-10:
                return None
            maximum = max(maximum, difference)
    height = abs(ends_after['start']['y'] - ends_after['end']['y'])
    if (not 0 < height < limit or abs(height - line_after['height']) > 1e-10
            or abs(height - right['height']) > 1e-10
            or abs(min(p['y'] for p in ends_after.values()) - line_after.get('y', float('inf'))) > 1e-10):
        return None
    return {'id': ident, 'normalization': 'bound_text_horizontal_zero_height_roundoff',
            'before_raw_height': 0, 'after_raw_height': right['height'],
            'maximum_native_endpoint_difference': maximum,
            'native_endpoints_before': ends_before, 'native_endpoints_after': ends_after,
            'expected_attachment_points': {side: binding_after[side]['expected'] for side in ('start', 'end')}}


def check_raw_preservation(before, after, op, *, group_evidence=None, arrangement_evidence=None):
    """Compare all raw properties, exempting only operation-owned fields."""
    import copy
    a, b = ({n['id']: n for n in raw['nodes']} for raw in (before, after))
    if len(a) != len(before['nodes']) or len(b) != len(after['nodes']):
        raise VerificationError('Raw readback requires unique object IDs')
    kind = op['kind']
    if kind in ALIGN_MODES:
        if arrangement_evidence is None and any(a[i].get('angle', 0) or b[i].get('angle', 0) for i in op['ids']):
            raise VerificationError('Rotated arrangement requires native bounds evidence')
        check_intent(projection(before), projection(after), op, from_raw=True, arrangement_evidence=arrangement_evidence)
    added, removed = b.keys() - a.keys(), a.keys() - b.keys()
    if kind in ('group', 'connect'):
        if len(added) != 1 or removed:
            raise VerificationError('Raw readback changed the requested object creation set')
    elif kind == 'append':
        if not added or removed:
            raise VerificationError('Raw append must preserve all existing object IDs')
    elif kind == 'delete':
        if added or removed != set(op['delete_ids']):
            raise VerificationError('Raw deletion did not match the explicit deletion set')
    elif kind == 'ungroup':
        if added or removed != {op['id']}:
            raise VerificationError('Raw ungroup did not match the requested group')
    elif added or removed:
        raise VerificationError('Raw readback changed the object ID set')
    layer_normalizations = deletion_layer_normalization(before, after, op)
    layer_normalizations.update(group_layer_normalization(before, after, op))
    needs_projection = kind in ('style','reconnect','line_type','path','curve_point','connect') or (
        kind != 'undo' and any(n.get('type') == 'group' for n in before['nodes']))
    before_projection, after_projection = (projection(before), projection(after)) if needs_projection else ([], [])
    cache_exceptions = []
    if kind != 'undo' and group_evidence is not None and any(n.get('type') == 'group' for n in before['nodes']):
        before_projection = canonical_group_projection(before_projection, group_evidence.get('before'))
        after_projection = canonical_group_projection(after_projection, group_evidence.get('after'))
        affected = operation_target_ids(before_projection, op)
        parents = {n['parent_id'] for n in before_projection if n['id'] in affected and n.get('parent_id')}
        after_canonical = {n['id']:n for n in after_projection}
        for ident in parents:
            if ident not in a or ident not in b:
                continue
            geometry = ('x', 'y', 'width', 'height')
            if all(caption_position_equivalent(a[ident].get(k), b[ident].get(k)) for k in geometry):
                continue
            if not all(finite_number(b[ident].get(k)) and abs(b[ident][k]-after_canonical[ident][k]) <= 1e-3 for k in geometry):
                raise VerificationError('Changed raw group cache does not match native member bounds')
            cache_exceptions.append({'id':ident, 'normalization':'native_derived_group_bounds_cache',
                                     'raw_bounds':{k:b[ident][k] for k in geometry}})
    derived_parents = (check_group_bounds(before_projection, after_projection, op, group_evidence=group_evidence)
                       if op.get('kind') != 'undo' and any(n.get('type') == 'group' for n in before['nodes']) else set())
    derived_parents.update(e['id'] for e in cache_exceptions)
    horizontal_roundoff = {}
    for ident in a.keys() & b.keys():
        exception = bound_text_zero_height_roundoff(ident, a[ident], b[ident], op, group_evidence)
        if exception:
            horizontal_roundoff[ident] = exception
    cache_exceptions.extend(horizontal_roundoff.values())
    def strip_parent_bounds(ident, left, right):
        if ident in horizontal_roundoff:
            left.pop('height', None)
            right.pop('height', None)
        if ident in derived_parents:
            for node in (left, right):
                for field in ('x', 'y', 'width', 'height'):
                    node.pop(field, None)
    if op['kind'] in ('caption', 'caption_position', 'caption_format'):
        if a.keys() != b.keys() or len(a) != len(before['nodes']) or len(b) != len(after['nodes']):
            raise VerificationError('Caption operation changed the object ID set or duplicated an ID')
        check_intent(projection(before), projection(after), op, from_raw=True)
        target = op['id']
        default_caption_exceptions = []
        for ident in a:
            left, right = copy.deepcopy(a[ident]), copy.deepcopy(b[ident])
            strip_parent_bounds(ident, left, right)
            if ident == target:
                lc, rc = left['connector'], right['connector']
                if op['kind'] == 'caption_format':
                    if 'font_size' in op:
                        lc['captions']['data'][0].pop('font_size', None)
                        rc['captions']['data'][0].pop('font_size', None)
                elif op['kind'] == 'caption_position':
                    for field, parameter in (('caption_position', 'position'), ('caption_position_type', 'placement')):
                        if parameter in op:
                            lc.pop(field, None)
                            rc.pop(field, None)
                elif not op['text']:
                    for field in ('captions', 'caption_position', 'caption_position_type'):
                        if field in rc:
                            raise VerificationError('Clearing a caption must remove its caption and position fields')
                        lc.pop(field, None)
                elif lc.get('captions', {}).get('data'):
                    lc['captions']['data'][0].pop('text', None)
                    rc['captions']['data'][0].pop('text', None)
                else:
                    captions = rc.get('captions', {})
                    entries = captions.get('data', [])
                    default_fields = CAPTION_DEFAULT_RAW_FIELDS
                    if len(entries) == 1 and 'theme_text_color_code' in entries[0]:
                        if entries[0]['theme_text_color_code'] != -1 or type(entries[0]['theme_text_color_code']) is not int or entries[0].get('text_color_type') != 0:
                            raise VerificationError('New caption theme color is not the verified native default')
                        default_fields = default_fields | {'theme_text_color_code'}
                        default_caption_exceptions.append({'id':target, 'normalization':'native_default_caption_theme',
                                                           'theme_text_color_code':-1, 'text_color_type':0})
                    if (set(captions) != {'data'} or len(entries) != 1
                            or set(entries[0]) - default_fields):
                        raise VerificationError('Adding a caption introduced unverified default format fields')
                    for field in ('captions', 'caption_position', 'caption_position_type'):
                        if field != 'captions' and field in lc and lc[field] != rc.get(field):
                            raise VerificationError('Adding a caption changed an existing position field')
                        lc.pop(field, None)
                        rc.pop(field, None)
            # Caption edits do not move, restyle or restack any existing object.
            if json.dumps(left, sort_keys=True) != json.dumps(right, sort_keys=True):
                raise VerificationError('Unexpected raw property change on object ' + ident)
        if (op['kind'] == 'caption_format' and 'font_size' in op
                and not caption_position_equivalent(b[target]['connector']['captions']['data'][0].get('font_size'), op['font_size'])):
            return cache_exceptions + [{'id':target,'normalization':'cli_caption_font_size_truncation',
                     'requested_font_size':op['font_size'],
                     'raw_font_size':b[target]['connector']['captions']['data'][0].get('font_size'),
                     'native_reopen_required':True}]
        return cache_exceptions + default_caption_exceptions
    if op['kind'] in ('style', 'reconnect', 'line_type', 'path', 'curve_point', 'connect'):
        if len(a) != len(before['nodes']) or len(b) != len(after['nodes']):
            raise VerificationError('Local edit requires unique object IDs')
        check_scope(before_projection, after_projection, op, from_raw=True, group_evidence=group_evidence)
        if op['kind'] != 'connect' and a.keys() != b.keys():
            raise VerificationError('Local edit changed the object ID set')
        target = op.get('id')
        for ident in a:
            left, right = copy.deepcopy(a[ident]), copy.deepcopy(b[ident])
            strip_parent_bounds(ident, left, right)
            if ident == target:
                if op['kind'] == 'style':
                    for key in op['style']:
                        if key == 'text_color':
                            if left['type'] == 'connector':
                                old_text = left['connector'].get('captions', {}).get('data', [])
                                new_text = right['connector'].get('captions', {}).get('data', [])
                                if not old_text or len(old_text) != len(new_text):
                                    raise VerificationError('Text color requires preserving existing caption entries')
                                old_text, new_text = old_text[0], new_text[0]
                            else:
                                old_text, new_text = left.get('text', {}), right.get('text', {})
                            if (type(old_text.get('text_color_type')) is int and old_text['text_color_type'] == 0
                                    and type(new_text.get('text_color_type')) is int and new_text['text_color_type'] == 1
                                    and 'theme_text_color_code' not in new_text):
                                old_text.pop('theme_text_color_code', None)
                            for text in (old_text, new_text):
                                text.pop('text_color', None)
                                text.pop('text_color_type', None)
                        else:
                            for node in (left, right):
                                node.get('style', {}).pop(key, None)
                                if key.endswith('_color'):
                                    node.get('style', {}).pop(key + '_type', None)
                    for node in (left, right):
                        if node.get('style') == {}:
                            node.pop('style')
                else:
                    for node in (left, right):
                        c = node['connector']
                        if op['kind'] == 'reconnect':
                            for side in ('start', 'end'):
                                if side + '_id' in op:
                                    old_endpoint = (a[ident]['connector'].get(side + '_object') or
                                                    a[ident]['connector'].get(side, {}).get('attached_object', {}))
                                    if old_endpoint.get('id'):
                                        c.get(side + '_object', {}).pop('id', None)
                                        c.get(side, {}).get('attached_object', {}).pop('id', None)
                                    else:
                                        c.pop(side + '_object', None)
                                        c.get(side, {}).pop('attached_object', None)
                                        c.get(side, {}).pop('position', None)
                        if op['kind'] == 'line_type':
                            c.pop('shape', None)
                        c.pop('turning_points', None)
                        for field in ('x', 'y', 'width', 'height'):
                            node.pop(field, None)
            if json.dumps(left, sort_keys=True) != json.dumps(right, sort_keys=True):
                raise VerificationError('Unexpected raw property change on object ' + ident)
        return cache_exceptions
    ids = set(op.get('ids', [])) | ({op['id']} if 'id' in op else set())
    for ident in list(ids):
        ids.update(a.get(ident, {}).get('children', []))
    kind = op['kind']
    exceptions = list(layer_normalizations.values()) + cache_exceptions
    def strip(node, path):
        current = node
        for key in path[:-1]:
            current = current.get(key, {})
        current.pop(path[-1], None)
    for ident in a.keys() & b.keys():
        left, right = copy.deepcopy(a[ident]), copy.deepcopy(b[ident])
        strip_parent_bounds(ident, left, right)
        paths = []
        if ident in layer_normalizations:
            paths.append(('z_index',))
        if kind == 'undo' and 'locked' not in left and right.get('locked') is False:
            paths.append(('locked',))
            exceptions.append({'id':ident, 'normalization':'undo_missing_locked_to_false'})
        if kind == 'undo':
            for field in ('h_flip', 'v_flip'):
                if field not in left.get('style', {}) and right.get('style', {}).get(field) is False:
                    paths.append(('style',field))
                    exceptions.append({'id':ident,'normalization':'undo_missing_'+field+'_to_false'})
        c = a[ident].get('connector', {})
        target_parent = a.get(op.get('id'), {}).get('parent_id')
        old_turning, new_turning = c.get('turning_points'), b[ident].get('connector', {}).get('turning_points')
        if (kind in ('text','font') and target_parent and left.get('parent_id') == target_parent
                and c.get('shape') == 'curve' and old_turning != new_turning
                and isinstance(group_evidence, dict)
                and all(a.get((c.get(side + '_object') or c.get(side, {}).get('attached_object', {})).get('id'), {}).get('parent_id')
                        == target_parent for side in ('start','end'))
                and isinstance(old_turning,list) and isinstance(new_turning,list)
                and len(old_turning) == len(new_turning)
                and all(valid_point(p) for p in old_turning+new_turning)
                and all(abs(p[k]-q[k]) <= 1e-6 for p,q in zip(old_turning,new_turning) for k in ('x','y'))):
            native_before = {n['id']:n for n in group_evidence.get('native_before', [])}
            native_after = {n['id']:n for n in group_evidence.get('native_after', [])}
            lp,rp = native_before.get(ident,{}).get('points'),native_after.get(ident,{}).get('points')
            endpoints_before = group_evidence.get('native_endpoints_before',{}).get(ident,{})
            endpoints_after = group_evidence.get('native_endpoints_after',{}).get(ident,{})
            valid_bindings = all(any(r.get('id')==ident and r.get('valid') is True
                                    for r in group_evidence.get(key,[]))
                                 for key in ('bindings_before','bindings_after'))
            if (isinstance(lp,list) and isinstance(rp,list) and len(lp)==len(rp)
                    and all(valid_point(p) for p in lp+rp)
                    and set(endpoints_before)==set(endpoints_after)=={'start','end'}
                    and all(valid_point(p) for p in [*endpoints_before.values(),*endpoints_after.values()])
                    and valid_bindings
                    and all(abs(p[k]-q[k]) <= 1e-5 for p,q in zip(lp,rp) for k in ('x','y'))
                    and all(abs(endpoints_before[s][k]-endpoints_after[s][k]) <= 1e-5
                            for s in ('start','end') for k in ('x','y'))):
                paths.append(('connector','turning_points'))
                exceptions.append({'id':ident,'normalization':'grouped_text_curve_turning_point_roundoff',
                                   'before':old_turning,'after':new_turning,'maximum_difference':
                                   max((abs(p[k]-q[k]) for p,q in zip(old_turning,new_turning) for k in ('x','y')),default=0)})
        if (kind == 'text' and target_parent and left.get('parent_id') == target_parent
                and c.get('shape') == 'curve' and left.get('height') == 0
                and finite_number(right.get('height')) and 0 < right['height'] <= 1e-12
                and all(left.get(k) == right.get(k) for k in ('x', 'y', 'width'))
                and all(a.get((c.get(side + '_object') or c.get(side, {}).get('attached_object', {})).get('id'), {}).get('parent_id')
                        == target_parent for side in ('start', 'end'))):
            # The isolated grouped-text command preserves curve geometry but
            # serializes horizontal zero height as floating-point roundoff.
            paths.append(('height',))
            exceptions.append({'id': ident, 'normalization': 'grouped_text_curve_zero_height_roundoff',
                               'raw_height': right['height']})
        connected = any((c.get(side + '_object') or c.get(side, {}).get('attached_object', {})).get('id') in ids for side in ('start', 'end'))
        geometry = ('x', 'y', 'width')
        if (kind == 'text' and connected and ident not in ids and c
                and not left.get('parent_id') and not right.get('parent_id')
                and left.get('height') == right.get('height')
                and all(finite_number(left.get(k)) and finite_number(right.get(k))
                        and abs(left[k] - right[k]) <= TEXT_CONNECTOR_ROUNDOFF for k in geometry)
                and any(left[k] != right[k] for k in geometry)):
            # Re-saving a module's text re-serializes its bound root connectors
            # as float32; only sub-1e-4 drift of x/y/width is accepted, height
            # must stay identical.
            paths += [(k,) for k in geometry]
            exceptions.append({'id': ident, 'normalization': 'text_bound_connector_float32_roundoff',
                               'maximum_difference': max(abs(left[k] - right[k]) for k in geometry)})
        if ident in ids and kind == 'move':
            paths += [('x',), ('y',)]
        elif ident in ids and kind == 'resize':
            paths += [('width',), ('height',)]
        elif ident in ids and kind in ALIGN_MODES and ALIGN_MODES[kind][0] == 'y':
            paths += [('y',)]
        elif ident in ids and kind in ALIGN_MODES and ALIGN_MODES[kind][0] == 'x':
            paths += [('x',)]
        elif kind in ORDER_ACTIONS:
            paths += [('z_index',)]
        if connected and ident not in ids and (kind in ('move','resize') or kind in ALIGN_MODES):
            paths += [(k,) for k in ('x','y','width','height')]
            if c:
                paths += [('connector','turning_points')]
        if ident in ids:
            if kind in ('text', 'font') and left.get('type') == 'text_shape':
                if not finite_number(right.get('height'), True):
                    raise VerificationError('Native text height must stay positive and finite')
                paths.append(('height',))
            if kind == 'anchors':
                paths += [('connector',side+'_object',k) for side in ('start','end') if side in op for k in ('position','snap_to')]
                paths += [('connector',side,'attached_object',k) for side in ('start','end') if side in op for k in ('position','snap_to')]
                paths += [('connector','turning_points')] + [(k,) for k in ('x','y','width','height')]
            paths += {'text':[('text','text')], 'font':[('text','font_size')],
                      'arrow':[('connector','start','arrow_style'),('connector','end','arrow_style')],
                      'group':[('parent_id',)], 'ungroup':[('parent_id',)]}.get(kind, [])
        # The editor canonicalizes a legacy one-pixel straight horizontal line.
        if c.get('shape') == 'straight' and left.get('height') == 1 and right.get('height') == 0 and left.get('x') == right.get('x') and left.get('y') == right.get('y') and left.get('width') == right.get('width'):
            paths.append(('height',))
            exceptions.append({'id':ident, 'normalization':'horizontal_straight_height_1_to_0'})
        for path in paths:
            strip(left, path)
            strip(right, path)
        preserved = json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)
        if not preserved:
            raise VerificationError('Unexpected raw property change on object ' + ident)
    if kind in ORDER_ACTIONS:
        requested = set(op['ids'])
        old_parents, new_parents = raw_parent_ids(before['nodes']), raw_parent_ids(after['nodes'])
        for parent in {old_parents.get(i, '') for i in requested}:
            siblings = [i for i in a if i not in requested and old_parents.get(i, '') == parent]
            if any(new_parents.get(i, '') != parent for i in siblings):
                raise VerificationError('Unrequested objects changed parent during layer order')
            order = lambda lookup: sorted(siblings, key=lambda i:(lookup[i].get('z_index', 0), i))
            if order(a) != order(b):
                raise VerificationError('Unrequested objects changed their relative layer order')
    # Operations above preserve absolute layers as well as their order.
    untouched = (a.keys() & b.keys()) - ids
    old_parents, new_parents = raw_parent_ids(before['nodes']), raw_parent_ids(after['nodes'])
    for parent in {old_parents[i] for i in untouched}:
        siblings = {i for i in untouched if old_parents[i] == parent}
        if any(new_parents[i] != parent for i in siblings):
            raise VerificationError('Unrelated object parent changed')
        order = lambda lookup: sorted(siblings, key=lambda i:(lookup[i].get('z_index',0), i))
        if order(a) != order(b):
            raise VerificationError('Unrelated sibling stacking order changed')
    return exceptions


def validate_append_payload(payload):
    """Validate the supported native construction before any content call."""
    if not isinstance(payload, dict) or set(payload) != {'nodes'} or not isinstance(payload['nodes'], list) or not payload['nodes']:
        raise ValueError('Append requires a nonempty native nodes list')
    nodes = payload['nodes']
    if any(not isinstance(n, dict) or not isinstance(n.get('id'), str) or not n['id'] for n in nodes):
        raise ValueError('Append requires native objects with nonempty string IDs')
    ids = {n['id'] for n in nodes}
    if len(ids) != len(nodes):
        raise ValueError('Append requires nonempty unique IDs')

    def fields(value, allowed, name):
        if not isinstance(value,dict) or set(value)-allowed:
            raise ValueError('Unsupported native ' + name + ' fields')

    def finite_json(value):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError('Append values must be finite')
        if isinstance(value, dict):
            for child in value.values():
                finite_json(child)
        elif isinstance(value, list):
            for child in value:
                finite_json(child)

    def text(value):
        fields(value, CAPTION_DEFAULT_RAW_FIELDS | {'text_background_color','theme_text_color_code'}, 'text')
        if not isinstance(value, dict) or not isinstance(value.get('text'), str):
            raise ValueError('Native text must be an object owning a string')
        if 'font_size' in value and not finite_number(value['font_size'], True):
            raise ValueError('Native font size must be positive and finite')
        enums = {'angle':(0,90,180,270), 'font_weight':('regular','bold'),
                 'horizontal_align':('left','center','right'), 'vertical_align':('top','mid','bottom')}
        for key, choices in enums.items():
            if key in value and (isinstance(value[key], bool) or value[key] not in choices):
                raise ValueError('Unsupported native text ' + key)
        for key in ('italic','line_through','underline'):
            if key in value and type(value[key]) is not bool:
                raise ValueError('Native text decorations must be booleans')
        colors(value)

    def colors(value):
        for key, item in value.items():
            if key.endswith('_color') and (not isinstance(item,str) or not re.fullmatch(r'#[0-9a-fA-F]{6}',item)):
                raise ValueError('Native colors must be #RRGGBB')
            if key.endswith('_color_type') and (type(item) is not int or item not in (0,1)):
                raise ValueError('Native color types must be 0 or 1')
            if key.startswith('theme_') and key.endswith('_color_code') and type(item) is not int:
                raise ValueError('Native theme color codes must be integers')

    finite_json(payload)
    shapes = {n['id']:n for n in nodes if n.get('type') == 'composite_shape'}
    for n in nodes:
        fields(n, {'id','type','x','y','angle','width','height','locked','z_index','text','style','composite_shape','connector'}, 'node')
        kind = n.get('type')
        if kind not in ('composite_shape','text_shape','connector'):
            raise ValueError('Append only supports native shapes, text shapes and bound connectors')
        if (kind != 'composite_shape' and 'composite_shape' in n or kind != 'connector' and 'connector' in n
                or kind == 'connector' and 'text' in n):
            raise ValueError('Native object fields do not match its type')
        if type(n.get('z_index',0)) is not int or n.get('z_index',0) < 0:
            raise ValueError('Append relative layers must be nonnegative integers')
        if 'angle' in n and not finite_number(n['angle']):
            raise ValueError('Native object angle must be finite')
        if 'locked' in n and type(n['locked']) is not bool:
            raise ValueError('Native lock state must be a boolean')
        if (not all(finite_number(n.get(k)) for k in ('x','y','width','height')) or n['width'] < 0 or n['height'] < 0
                or kind != 'connector' and (n['width'] == 0 or n['height'] == 0)):
            raise ValueError('Append geometry must be finite and have valid dimensions')
        if kind == 'composite_shape':
            fields(n.get('composite_shape'), {'type'}, 'composite shape')
            if not isinstance(n.get('composite_shape'),dict) or n['composite_shape'].get('type') not in ('rect','round_rect','ellipse','diamond','parallelogram'):
                raise ValueError('Append supports rect, round_rect, ellipse, diamond and parallelogram native shapes')
        if kind in ('composite_shape','text_shape'):
            text(n.get('text'))
        if 'style' in n:
            style = n['style']
            fields(style, {'fill_color','fill_opacity','border_style','border_width','border_opacity','h_flip','v_flip',
                           'border_color','theme_fill_color_code','theme_border_color_code','fill_color_type','border_color_type'}, 'style')
            if not isinstance(style,dict):
                raise ValueError('Native style must be an object')
            colors(style)
            for key, choices in (('border_style',('solid','dash','dot')),('border_width',('extra_narrow','narrow','medium','bold'))):
                if key in style and style[key] not in choices:
                    raise ValueError('Unsupported native ' + key)
            for key in ('border_opacity','fill_opacity'):
                if key in style and (not finite_number(style[key]) or style[key] != 100):
                    raise ValueError('New native objects require opaque colors')
            for key in ('h_flip','v_flip'):
                if key in style and type(style[key]) is not bool:
                    raise ValueError('Native flip flags must be booleans')
        if kind != 'connector':
            continue
        c = n.get('connector')
        fields(c, {'start_object','end_object','start','end','captions','shape','turning_points','caption_auto_direction',
                   'caption_position','specified_coordinate','caption_position_type'}, 'connector')
        if not isinstance(c,dict) or c.get('shape') not in LINE_SHAPES:
            raise ValueError('Append requires a supported connector object')
        for key in ('specified_coordinate','caption_auto_direction'):
            if key in c and type(c[key]) is not bool:
                raise ValueError('Native connector flags must be booleans')
        if 'caption_position' in c and (not finite_number(c['caption_position']) or not 0 <= c['caption_position'] <= 1):
            raise ValueError('Native caption position must be in [0,1]')
        if 'caption_position_type' in c and (type(c['caption_position_type']) is not int or c['caption_position_type'] not in (0,1,2)):
            raise ValueError('Unsupported native caption placement')
        if 'captions' in c:
            captions = c['captions']
            fields(captions, {'data'}, 'captions')
            if (not isinstance(captions,dict) or not isinstance(captions.get('data'),list) or len(captions['data']) > 1):
                raise ValueError('Append supports at most one independent line label')
            for caption in captions['data']:
                text(caption)
        points = c.get('turning_points',[])
        if not isinstance(points,list) or not all(valid_point(p) for p in points) or c['shape']=='straight' and points:
            raise ValueError('Native connector points must match its line type')
        for side in ('start','end'):
            endpoint, part = c.get(side+'_object'), c.get(side)
            fields(endpoint, {'id','snap_to','position'}, 'endpoint')
            fields(part, {'attached_object','arrow_style'}, 'bound line end')
            if not isinstance(part,dict) or not isinstance(endpoint,dict) or endpoint.get('id') not in shapes:
                raise ValueError('Append connector endpoints must bind new native shapes')
            if part.get('arrow_style','none') not in ARROW_STYLES:
                raise ValueError('Unsupported native arrow style')
            if endpoint != part.get('attached_object'):
                raise ValueError('Append connector has conflicting or invalid edge anchors')
            try:
                validate_operation_parameters({'kind':'anchors','id':n['id'],side:{k:v for k,v in endpoint.items() if k!='id'}})
            except VerificationError as error:
                raise ValueError('Append connector has conflicting or invalid edge anchors') from error
        if c['start_object']['id'] == c['end_object']['id']:
            raise ValueError('Self connection is not supported')
        start,end = (shapes[c[side+'_object']['id']] for side in ('start','end'))
        sp,ep = (c[side+'_object']['position'] for side in ('start','end'))
        sx,sy = start['x']+start['width']*sp['x'],start['y']+start['height']*sp['y']
        ex,ey = end['x']+end['width']*ep['x'],end['y']+end['height']*ep['y']
        if not equivalent([n['x'],n['y'],n['width'],n['height']], [min(sx,ex),min(sy,ey),abs(ex-sx),abs(ey-sy)]):
            raise ValueError('Connector geometry is stale or uses unsupported anchors')
    return payload


def check_appended_raw(payload, saved, mapping):
    """Check every requested field after resolving the service-assigned IDs.

    Service-added defaults do not erase or alter an explicitly requested field.
    The only requested-field normalization observed in the isolated fixtures is
    RGB letter case (IDs and references are already resolved by the mapping).
    """
    current = {n['id']:n for n in saved['nodes']}
    exceptions = []
    caption_defaults = dict(angle=0, font_weight='regular', horizontal_align='center', vertical_align='mid',
                            italic=False, line_through=False, underline=False,
                            text_background_color_type=0, theme_text_background_color_code=-1)
    def compare(wanted, actual, ident, path=()):
        if isinstance(wanted,dict):
            if not isinstance(actual,dict) or not set(wanted) <= set(actual):
                raise VerificationError('Appended raw fields are missing: ' + ident + '/' + '/'.join(path))
            for key,value in wanted.items():
                value = mapping.get(value,value) if key=='id' and isinstance(value,str) else value
                compare(value,actual[key],ident,(*path,key))
            # These label additions were witnessed in the isolated append
            # fixtures. A server-added bold/italic label is not a valid default.
            defaults = caption_defaults if path==('connector','captions','data','0') else (
                dict(caption_position=.5,caption_position_type=0) if path==('connector',) and 'captions' in wanted else {})
            for key in (actual.keys()-wanted.keys()) & defaults.keys():
                compare(defaults[key],actual[key],ident,(*path,key))
                exceptions.append({'id':ident,'path':list((*path,key)), 'normalization':'service_caption_default'})
        elif isinstance(wanted,list):
            if not isinstance(actual,list) or len(wanted)!=len(actual):
                raise VerificationError('Appended raw list differs: ' + ident + '/' + '/'.join(path))
            for index,(left,right) in enumerate(zip(wanted,actual)):
                compare(left,right,ident,(*path,str(index)))
        elif path and path[-1].endswith('_color') and isinstance(wanted,str) and isinstance(actual,str) and wanted.lower()==actual.lower():
            if wanted != actual:
                exceptions.append({'id':ident,'path':list(path),'normalization':'rgb_letter_case'})
        elif isinstance(wanted,bool) or isinstance(actual,bool):
            if type(wanted) is not type(actual) or wanted!=actual:
                raise VerificationError('Appended raw property differs: ' + ident + '/' + '/'.join(path))
        elif isinstance(wanted,(int,float)) and isinstance(actual,(int,float)):
            if not math.isfinite(wanted) or not math.isfinite(actual) or abs(wanted-actual)>1e-6:
                raise VerificationError('Appended raw number differs: ' + ident + '/' + '/'.join(path))
        elif type(wanted) is not type(actual) or wanted!=actual:
            raise VerificationError('Appended raw property differs: ' + ident + '/' + '/'.join(path))
    for node in payload['nodes']:
        ident = mapping[node['id']]
        if ident not in current:
            raise VerificationError('Appended native ID is missing: ' + ident)
        compare(node,current[ident],ident)
    return exceptions


def match_append(before, after, intended):
    """Resolve server-assigned IDs only when topology and geometry match uniquely."""
    old = {n['id']: n for n in before}
    current = {n['id']: n for n in after}
    if any(k not in current or not equivalent(v, current[k]) for k, v in old.items()):
        raise VerificationError('Append changed an existing object')
    added = {k: v for k, v in current.items() if k not in old}
    if len(added) != len(intended):
        raise VerificationError('Append object count has not converged')
    mapping = {ident:ident for ident in old}
    for kind in ('shape', 'text', 'connector'):
        for node in [n for n in intended if n['kind'] == kind]:
            wanted = {k: v for k, v in node.items() if k != 'id'}
            if kind == 'connector':
                for side in ('start', 'end'):
                    field = side + '_id'
                    if wanted[field]:
                        wanted[field] = mapping[wanted[field]]
            candidates = [ident for ident, obj in added.items() if equivalent(wanted, {k: v for k, v in obj.items() if k != 'id'})]
            if len(candidates) != 1:
                raise VerificationError('Append ID mapping is missing or ambiguous')
            mapping[node['id']] = candidates[0]
            del added[candidates[0]]
    if added:
        raise VerificationError('Unexpected appended object')
    return {ident:actual for ident,actual in mapping.items() if ident not in old}


class Runner:
    def __init__(self, request, output, proxy_url, timeout=45):
        validate_target(request)
        self.request, self.output, self.timeout = request, Path(output), timeout
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('Timeout must be a positive finite number')
        u = urlparse(proxy_url)
        if u.scheme != 'http' or u.hostname not in ('127.0.0.1', 'localhost', '::1') or u.username or u.password or u.path not in ('', '/') or u.query or u.fragment:
            raise ValueError('Proxy must be an existing loopback HTTP service')
        self.proxy = proxy_url.rstrip('/')
        self.token = self.task = self.tab = None
        self.uncertain = False
        self.index = 0
        self.report = {'status': 'running', 'steps': [], 'pages': [], 'cleanup_receipts': []}
        self.cli = shutil.which('lark-cli.exe') or shutil.which('lark-cli')
        if self.cli and Path(self.cli).suffix.lower() != '.exe' and __import__('os').name == 'nt':
            binary = Path(self.cli).parent / 'node_modules' / '@larksuite' / 'cli' / 'bin' / 'lark-cli.exe'
            if not binary.is_file():
                raise ValueError('Native lark-cli.exe not found next to the npm launcher')
            self.cli = str(binary)
        if not self.cli:
            raise ValueError('lark-cli is not installed')
        self.adapter = Path(__file__).with_name('editor.js').read_text(encoding='utf-8')
        self.output.mkdir(parents=True, exist_ok=False)

    def write(self, name, data):
        (self.output / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')

    @contextmanager
    def time_budget(self, seconds=None, deadline=None):
        """Nested observations inherit the earlier absolute deadline."""
        previous = getattr(self, 'deadline', None)
        limit = deadline if deadline is not None else time.monotonic() + seconds
        self.deadline = min(previous, limit) if previous is not None else limit
        try:
            self.require_time()
            yield self.deadline
        finally:
            self.deadline = previous

    def require_time(self):
        deadline = getattr(self, 'deadline', None)
        if deadline is None:
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DeadlineExceeded('Observation deadline exceeded; content calls were not replayed')
        return remaining

    def transport_timeout(self, maximum):
        remaining = self.require_time()
        return min(maximum, remaining) if remaining is not None else maximum

    def read_response(self, response, maximum=None):
        """One socket read at a time, with the same total HTTP budget."""
        chunks, size = [], 0
        while True:
            timeout = self.transport_timeout(45)
            sock = getattr(getattr(getattr(response, 'fp', None), 'raw', None), '_sock', None)
            if sock is not None:
                sock.settimeout(timeout)
            amount = min(65536, maximum-size) if maximum is not None else 65536
            if amount <= 0:
                break
            chunk = getattr(response, 'read1', response.read)(amount)
            self.require_time()
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return b''.join(chunks)

    def command(self, args):
        try:
            with self.time_budget(60):
                return self._command(args)
        except DeadlineExceeded as error:
            if not getattr(error, 'cli_process_started', False):
                error.content_write_started = False
            raise

    def _command(self, args):
        try:
            timeout = self.transport_timeout(60)
            process = subprocess.Popen([self.cli, *args], cwd=self.output, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True, encoding='utf-8', shell=False)
        except (OSError, DeadlineExceeded) as error:
            error.content_write_started = False
            raise
        try:
            stdout, stderr = process.communicate(timeout=min(timeout, self.transport_timeout(60)))
            self.require_time()
            result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
        except Exception as error:
            error.cli_process_started = True
            try:
                process.kill()
                process.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
            raise
        finally:
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
        try:
            return self.cli_result(result)
        except Exception as error:
            error.cli_process_started = True
            raise

    def cli_result(self, result):
        try:
            payload = json.loads(result.stdout)
        except (ValueError, TypeError):
            try:
                payload = json.loads(result.stderr)
            except (ValueError, TypeError):
                raise VerificationError('CLI did not return JSON; inspect local CLI authentication') from None
        if result.returncode or payload.get('ok') is not True:
            details = safe_cli_error(payload)
            self.write(f'cli-error-{self.index:03d}.json', {'exit_code':result.returncode,'details':details})
            if '2890007' in json.dumps(payload):
                raise NotReady('Whiteboard export is not ready')
            raise VerificationError('CLI operation failed; no automatic write retry: ' + json.dumps(details, ensure_ascii=False))
        try:
            self.require_time()
        except DeadlineExceeded as error:
            error.cli_process_started = True
            raise
        return payload

    def export(self):
        self.index += 1
        name = f'raw-{self.index:03d}.json'
        response = self.command(['whiteboard', '+export', '--whiteboard-token', self.request['whiteboard_token'], '--output-type', 'raw', '--output', name, '--as', 'user'])
        if not (self.output / name).exists() and response.get('data', {}).get('msg') == 'whiteboard is empty':
            self.write(name, {'nodes':[]})
        raw = json.loads((self.output / name).read_text(encoding='utf-8-sig'))
        return raw, name

    def call(self, path, data=None, auth=True):
        with self.time_budget(45):
            return self._call(path, data, auth)

    def _call(self, path, data, auth):
        headers = {'Content-Type': 'application/json', 'Idempotency-Key': str(uuid.uuid4())}
        if auth:
            headers['Authorization'] = 'Bearer ' + self.token
        req = urllib.request.Request(self.proxy + path, headers=headers, data=None if data is None else json.dumps(data).encode())
        try:
            with urllib.request.urlopen(req, timeout=self.transport_timeout(45)) as r:
                payload = self.read_response(r)
        except urllib.error.HTTPError as error:
            # Keep the proxy's own status and error code for the report; the
            # endpoint name carries no task, tab or document identity.
            error.proxy_endpoint = path.rsplit('/', 1)[-1]
            read_proxy_error_code(error)
            raise
        self.require_time()
        value = json.loads(payload)
        self.require_time()
        return value

    def screenshot(self, timeout=45):
        with self.time_budget(timeout):
            return self._screenshot(timeout)

    def _screenshot(self, timeout):
        req = urllib.request.Request(self.proxy + '/v2/tabs/' + self.tab + '/screenshot?format=png',
                                     headers={'Authorization': 'Bearer ' + self.token})
        with urllib.request.urlopen(req, timeout=self.transport_timeout(timeout)) as response:
            data = self.read_response(response, 16_000_001)
        self.require_time()
        if len(data) > 16_000_000:
            raise VerificationError('Preview exceeds the screenshot size limit')
        return data

    def capture_preview(self):
        try:
            with self.time_budget(min(self.timeout, 45)):
                return self._capture_preview()
        except DeadlineExceeded:
            self.report.update(visual_status='unavailable', visual_reason='Preview exceeded its observation deadline')

    def _capture_preview(self):
        """Observe the owned page without replaying edits or discarding undo."""
        baseline = self.editor({'kind':'inspect'})
        if baseline.get('entered') is False:
            self.enter_editor(baseline)
            baseline = self.editor({'kind':'inspect'})
        baseline_save = baseline.get('native_save')
        if baseline_save is not None and not self.native_save_ready(baseline):
            raise VerificationError('Board is not saved while establishing the preview baseline')
        self.editor({'kind':'observe'}, baseline['nodes'])
        affected = {ident for step in self.report.get('steps', [])
                    for field in ('changed', 'added') for ident in step.get('diff', {}).get(field, [])}
        for step in self.report.get('steps', []):
            if step.get('execution_status') not in ('submitted', 'returned'):
                continue
            affected.update(operation_target_ids(baseline['nodes'], step.get('operation', {})))
            before, after = step.get('before_render_alpha', {}), step.get('after_render_alpha', {})
            affected.update(ident for ident in before.keys() | after.keys()
                            if not self.alpha_equivalent({ident:before.get(ident,{})}, {ident:after.get(ident,{})}))
        label_ids = {n['id'] for n in baseline['nodes'] if n.get('kind') == 'connector' and n.get('caption_texts')
                     and (not self.request.get('operations') or n['id'] in affected)}
        previous = None
        # Native pixels avoid the browser capture target lock, which can remain
        # held after a client transport timeout. Both paths keep the same fences.
        native_fallback = getattr(self,'prefer_native_preview',True)
        fallback_reason = None
        attempts = 0
        # A fallback or viewport change may resample, but cannot extend the
        # overall observation budget.
        deadline = self.deadline

        def same_content(state):
            if baseline_save is not None:
                native_same = (self.native_save_ready(state, minimum_applied_version=baseline_save['applied_version'])
                               and state['native_save']['applied_version'] == baseline_save['applied_version'])
            else:
                native_same = state.get('native_save') is None
            return (native_same and equivalent(state.get('nodes'), baseline.get('nodes'))
                    and self.alpha_equivalent(state.get('render_alpha'), baseline.get('render_alpha'))
                    and equivalent(state.get('line_endpoints'), baseline.get('line_endpoints'))
                    and state.get('seq') == baseline.get('seq')
                    and state.get('savedSeq') == baseline.get('savedSeq')
                    and state.get('seq') is not None and state.get('seq') == state.get('savedSeq'))

        while time.monotonic() < deadline:
            time.sleep(self.transport_timeout(1))
            self.require_time()
            current = self.editor({'kind':'inspect'})
            self.require_time()
            if not same_content(current):
                raise VerificationError('Board changed while capturing the saved preview; reread before editing')
            viewport = current.get('viewport') or {}
            rect = viewport.get('rect')
            if not rect or not all(finite_number(rect.get(k), k in ('width','height')) for k in ('x','y','width','height')):
                break
            geometry = current.get('label_geometry') or {}
            for ident in label_ids:
                label = geometry.get(ident) or {}
                box = label.get('screen_rect') or {}
                if (not label.get('available') or not all(finite_number(box.get(k), k in ('width','height')) for k in ('x','y','width','height'))
                        or box['x'] < rect['x']-1 or box['y'] < rect['y']-1
                        or box['x']+box['width'] > rect['x']+rect['width']+1
                        or box['y']+box['height'] > rect['y']+rect['height']+1):
                    self.report.update(visual_status='unavailable',visual_reason='Edited label is outside the visible board viewport: '+ident)
                    return
            attempts += 1
            self.report['preview_attempts'] = attempts
            if not native_fallback:
                remaining = deadline-time.monotonic()
                if remaining <= 0:
                    break
                try:
                    # A slow browser transfer must leave time for the canvas
                    # fallback inside the same observation budget.
                    frame = self.screenshot(timeout=min(5,remaining))
                except Exception as error:
                    native_fallback = True
                    fallback_reason = 'browser_transport_error'
                    self.report.update(preview_fallback_reason=fallback_reason,
                                       preview_browser_error=type(error).__name__)
                    previous = None
            if native_fallback:
                try:
                    payload = self.editor({'kind':'canvas_preview'}, current['nodes'])
                    self.require_time()
                    if payload.get('viewport') != viewport:
                        previous = None
                        continue
                    data_url = payload.get('data_url', '')
                    if not data_url.startswith('data:image/png;base64,') or len(data_url) > 22_000_000:
                        raise VerificationError('Native canvas preview is unavailable or too large')
                    frame = base64.b64decode(data_url.partition(',')[2], validate=True)
                except DeadlineExceeded:
                    raise
                except VerificationError:
                    native_fallback = False
                    fallback_reason = 'native_canvas_unavailable'
                    self.report['preview_fallback_reason'] = fallback_reason
                    previous = None
                    continue
            after = self.editor({'kind':'inspect'})
            self.require_time()
            if not same_content(after):
                raise VerificationError('Board changed while capturing the saved preview; reread before editing')
            if (after.get('viewport') != viewport
                    or not equivalent(after.get('label_geometry') or {}, geometry)):
                previous = None
                continue
            pixel_rect = dict(x=0,y=0,width=rect['width'],height=rect['height']) if native_fallback else rect
            try:
                visible = png_has_board_ink(frame, pixel_rect, viewport.get('device_pixel_ratio', 1))
                for ident in label_ids:
                    box = dict(geometry[ident]['screen_rect'])
                    if native_fallback:
                        box.update(x=box['x']-rect['x'],y=box['y']-rect['y'])
                    if not png_has_board_ink(frame, box, viewport.get('device_pixel_ratio', 1), min_ink=1):
                        visible = False
                        break
            except (ValueError, struct.error, zlib.error):
                visible = False
            digest = hashlib.sha256(frame).hexdigest()
            self.report['preview_last_frame_visible'] = visible
            # This excludes blank transitions and a changing frame. It does not
            # establish legibility, label correctness or absence of overlap.
            frame_identity = (digest, json.dumps(viewport, sort_keys=True), json.dumps(geometry, sort_keys=True))
            if visible and frame_identity == previous:
                self.require_time()
                (self.output / 'preview.png').write_bytes(frame)
                self.write('visual-feedback.json', current)
                self.require_time()
                self.report.update(visual_status='needs_review', preview='preview.png',
                                   visual_feedback='visual-feedback.json',
                                   preview_source='native_canvas' if native_fallback else 'browser_screenshot')
                if fallback_reason:
                    self.report['preview_fallback_reason'] = fallback_reason
                return
            previous = frame_identity if visible else None
            if not native_fallback and ((attempts >= 2 and not visible) or attempts >= 3):
                native_fallback = True
                fallback_reason = 'browser_blank_frames' if not visible else 'browser_unstable_frames'
                self.report['preview_fallback_reason'] = fallback_reason
                previous = None
        self.report.update(visual_status='unavailable', visual_reason='No stable nonwhite board frame; inspect a fresh read-only page')

    def observe_saved(self):
        try:
            self.capture_preview()
        except Exception as error:
            self.report.update(visual_status='unavailable', visual_error=type(error).__name__,
                               visual_reason=str(error) if isinstance(error, VerificationError)
                               else 'Preview transport or runtime failure; saved edits were not replayed')

    def editor(self, operation, expected=None):
        identity = getattr(self, 'document_identity', None)
        if not identity:
            raise VerificationError('CLI document identity must be verified before using the editor')
        request = dict(document_url=self.page_document_url, docx_token=identity['docx_token'],
                       whiteboard_token=self.request['whiteboard_token'])
        request.update(operation=operation, expected=expected)
        expression = '(()=>{try{return (' + self.adapter.rstrip().rstrip(';') + ')(' + json.dumps(request, ensure_ascii=True) + ')}catch(e){return {adapter_error:String(e.message),content_write_started:typeof e.content_write_started==="boolean"?e.content_write_started:null}}})()'
        response = self.call('/v2/tabs/' + self.tab + '/eval', {'expression': expression})
        value = response.get('value')
        if isinstance(value, str):
            value = json.loads(value)
        if isinstance(value, dict) and value.get('adapter_error'):
            error = VerificationError('Editor: ' + value['adapter_error'])
            error.content_write_started = value.get('content_write_started')
            raise error
        if not isinstance(value, dict) or value.get('error') or value.get('ok') is False:
            raise VerificationError('Editor rejected operation or returned an invalid response')
        return value

    def ensure_document_edit_mode(self):
        """Switch the containing Docx from read mode before native board entry.

        The embedded whiteboard can report ``can_edit=false`` while the
        containing document is still in its read-mode view. The document
        header can contain a hidden duplicate mode button, so click only the
        uniquely visible control, then select its exact edit-mode menu item.
        """
        def staged_call(stage, path, data, coordinates=None):
            try:
                return self.call(path, data)
            except Exception as error:
                error.mode_stage = stage
                if isinstance(coordinates, dict):
                    error.mode_coordinates = coordinates
                if isinstance(error, urllib.error.HTTPError):
                    read_proxy_error_code(error)
                raise

        # A long document in a background tab can need far more than five
        # seconds; inside the shared loading budget wait until that deadline.
        shared_deadline = getattr(self, 'deadline', None)
        ready_deadline = (shared_deadline if shared_deadline is not None
                          else time.monotonic() + min(5.0, self.transport_timeout(5.0)))
        ready_started = time.monotonic()
        while True:
            if ready_deadline - time.monotonic() <= 0:
                raise VerificationError('Document page did not finish loading before edit-mode selection')
            self.require_time()
            ready = staged_call('document_ready_state', '/v2/tabs/' + self.tab + '/eval',
                                {'expression':'document.readyState'}).get('value')
            if ready == 'complete':
                break
            remaining = ready_deadline - time.monotonic()
            if remaining <= 0:
                raise VerificationError('Document page did not finish loading before edit-mode selection')
            time.sleep(min(0.2, remaining))

        expression = r'''(()=>{
          const visible = element => {
            const rect = element.getBoundingClientRect();
            const style = getComputedStyle(element);
            return rect.width > 0 && rect.height > 0 && rect.right > 0 && rect.bottom > 0
              && rect.left < innerWidth && rect.top < innerHeight
              && style.display !== 'none' && style.visibility !== 'hidden' && Number(style.opacity || 1) > 0;
          };
          const controls = [...document.querySelectorAll('button[data-selector="docs-mode-switch"]')]
            .filter(visible);
          if (controls.length !== 1) {
            return {clicked:false, reason:controls.length ? 'DOCUMENT_MODE_CONTROL_AMBIGUOUS' : 'DOCUMENT_MODE_CONTROL_UNAVAILABLE', count:controls.length};
          }
          const control = controls[0];
          const ssr = String(control.className || '').includes('header-ssr-layout');
          const text = (control.innerText || '').trim() || (control.textContent || '').trim();
          if (ssr) return {clicked:false, reason:'DOCUMENT_MODE_CONTROL_HYDRATING', text};
          if (!['编辑', 'Editing'].includes(text)) return {clicked:false, reason:'DOCUMENT_MODE_NOT_READ_MODE', text};
          const rect = control.getBoundingClientRect();
          return {clicked:true, text, x:rect.left + rect.width/2, y:rect.top + rect.height/2,
            viewport:{width:window.innerWidth,height:window.innerHeight}};
        })()'''
        control_deadline = (shared_deadline if shared_deadline is not None
                            else time.monotonic() + min(10.0, self.transport_timeout(10.0)))
        can_capture = ('screenshot' in self.__dict__ and callable(self.screenshot)) or hasattr(self, 'proxy')
        control_render_requested = False
        while True:
            self.require_time()
            mode = staged_call('read_document_mode_control', '/v2/tabs/' + self.tab + '/eval',
                               {'expression': expression})
            value = mode.get('value') if isinstance(mode, dict) else None
            if isinstance(value, dict) and value.get('reason') == 'DOCUMENT_MODE_CONTROL_HYDRATING':
                remaining = control_deadline - time.monotonic()
                if remaining <= 0:
                    break
                if not control_render_requested and can_capture:
                    control_render_requested = True
                    try:
                        self.screenshot(timeout=min(remaining, self.transport_timeout(10.0)))
                        self.require_time()
                    except Exception as error:
                        error.mode_stage = 'render_document_mode_control'
                        raise
                    continue
                time.sleep(min(0.2, remaining))
                continue
            break
        ready_wait_ms = max(0, round((time.monotonic() - ready_started) * 1000))
        if isinstance(value, dict):
            value['ready_wait_ms'] = ready_wait_ms
            if control_render_requested:
                value['control_render_capture'] = True
        if isinstance(value, dict) and value.get('clicked') is True:
            x, y = value.get('x'), value.get('y')
            if not all(finite_number(v) for v in (x, y)):
                raise VerificationError('Document mode control returned invalid coordinates')
            click_bounds = value.get('viewport') if isinstance(value.get('viewport'), dict) else {}
            click_coordinates = {'x':x,'y':y,'viewport':click_bounds}
            clicked = staged_call('click_document_mode_control', '/v2/tabs/' + self.tab + '/click-at',
                                  {'x': x, 'y': y}, click_coordinates)
            if not isinstance(clicked, dict) or clicked.get('clicked') is not True:
                raise VerificationError('Document mode control click was not confirmed')
            mode['value']['click_method'] = 'background_click_at'

            menu_deadline = (self.deadline if hasattr(self, 'deadline')
                             else time.monotonic() + min(20.0, getattr(self, 'timeout', 20.0)))
            menu_render_requested = False
            menu_expression = r'''(()=>{
              const visible = element => {
                const rect = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                return rect.width > 0 && rect.height > 0 && rect.right > 0 && rect.bottom > 0
                  && rect.left < innerWidth && rect.top < innerHeight
                  && style.display !== 'none' && style.visibility !== 'hidden' && Number(style.opacity || 1) > 0;
              };
              const targets = ['编辑 可编辑文档', 'Editing Edit document directly'];
              const labelOf = element => (element.innerText || '').trim().replace(/\s+/g, ' ');
              const matches = [...document.querySelectorAll('[role="menuitem"]')]
                .filter(element => targets.includes(labelOf(element)));
              const options = matches.filter(visible);
              return {viewport:{width:window.innerWidth,height:window.innerHeight},
                offscreen_matches:matches.length-options.length, options:options.map(element => {
                  const rect = element.getBoundingClientRect();
                  return {text:labelOf(element),x:rect.left + rect.width/2,y:rect.top + rect.height/2};
                })};
            })()'''
            while True:
                self.require_time()
                menu = staged_call('read_document_edit_menu', '/v2/tabs/' + self.tab + '/eval',
                                   {'expression': menu_expression})
                menu_value = menu.get('value') if isinstance(menu, dict) else None
                options = menu_value.get('options') if isinstance(menu_value, dict) else None
                self.require_time()
                remaining = menu_deadline - time.monotonic()
                if remaining <= 0:
                    offscreen = menu_value.get('offscreen_matches', 0) if isinstance(menu_value, dict) else 0
                    if offscreen:
                        error = VerificationError('Document edit menu option exists but is outside the page viewport')
                        error.mode_stage = 'read_document_edit_menu'
                        error.mode_coordinates = {'offscreen_matches':offscreen,
                                                  'viewport':menu_value.get('viewport', {})}
                        raise error
                    raise VerificationError('Document edit menu option did not appear after opening the mode menu')
                if isinstance(options, list) and len(options) == 1:
                    option = options[0]
                    mx, my = option.get('x'), option.get('y')
                    if not all(finite_number(v) for v in (mx, my)):
                        raise VerificationError('Document edit menu returned invalid coordinates')
                    viewport = menu_value.get('viewport') if isinstance(menu_value, dict) else None
                    if (isinstance(viewport, dict) and all(finite_number(viewport.get(k)) for k in ('width','height'))
                            and not (0 <= mx < viewport['width'] and 0 <= my < viewport['height'])):
                        error = VerificationError('Document edit menu item remains outside the page viewport')
                        error.mode_stage = 'select_document_edit_menu'
                        error.mode_coordinates = {'x':mx,'y':my,'viewport':viewport}
                        raise error
                    menu_coordinates = {'x':mx,'y':my,'viewport':viewport or {}}
                    selected = staged_call('select_document_edit_menu',
                                            '/v2/tabs/' + self.tab + '/click-at', {'x': mx, 'y': my},
                                            menu_coordinates)
                    if not isinstance(selected, dict) or selected.get('clicked') is not True:
                        raise VerificationError('Document edit menu selection was not confirmed')
                    mode['value'].update(menu_option_selected=True,
                                         menu_option=option.get('text') or '编辑 可编辑文档',
                                         menu_click_method='background_click_at')
                    break
                if isinstance(options, list) and len(options) > 1:
                    raise VerificationError('Document edit menu option is ambiguous')
                offscreen = menu_value.get('offscreen_matches', 0) if isinstance(menu_value, dict) else 0
                if (offscreen or not options) and not menu_render_requested and can_capture:
                    # Dropdown mounting or positioning can wait for a background frame too.
                    menu_render_requested = True
                    try:
                        self.screenshot(timeout=min(remaining, self.transport_timeout(10.0)))
                        self.require_time()
                    except Exception as error:
                        error.mode_stage = 'render_document_edit_menu'
                        raise
                    mode['value']['menu_render_capture'] = True
                    continue
                time.sleep(min(0.2, remaining))
        return mode

    LEGACY_NATIVE_SAVE_SIGNATURES = ('8a287314', '45ddc75e', 'f0f97b1a')
    VERIFIED_NATIVE_SAVE_CONTRACT = 'io-order-channel-v1'

    @staticmethod
    def native_save_ready(state, fence=None, minimum_applied_version=None):
        """The legacy page sequence can remain zero while an IO action is queued."""
        receipt = state.get('native_save')
        if receipt is None:
            if fence is not None or minimum_applied_version is not None:
                raise VerificationError('Native save evidence is missing')
            return True
        if receipt.get('available') is not True:
            if fence is None and receipt.get('reason') == 'NATIVE_SAVE_INTERFACE_UNAVAILABLE':
                return False
            details = []
            if isinstance(receipt.get('reason'), str) and receipt['reason']:
                details.append(receipt['reason'])
            if isinstance(receipt.get('signature'), str) and receipt['signature']:
                details.append('signature=' + receipt['signature'])
            if isinstance(receipt.get('failed'), list) and receipt['failed']:
                details.append('failed=' + ','.join(str(x) for x in receipt['failed']))
            suffix = ' (' + ', '.join(details) + ')' if details else ''
            raise VerificationError('Native save interface is unavailable or unverified' + suffix)
        signature = receipt.get('signature')
        contract = receipt.get('contract')
        valid_hex_sig = isinstance(signature, str) and bool(re.fullmatch(r'[0-9a-f]{1,8}', signature))
        if contract is None:
            if signature not in Runner.LEGACY_NATIVE_SAVE_SIGNATURES:
                suffix = f' (signature={signature})' if isinstance(signature, str) and signature else ''
                raise VerificationError('Native save interface is unavailable or unverified' + suffix)
        elif contract != Runner.VERIFIED_NATIVE_SAVE_CONTRACT or not valid_hex_sig:
            raise VerificationError(
                f'Native save interface is unavailable or unverified (contract={contract}, signature={signature})')
        for key in ('applied_version', 'pending', 'ordered_pending', 'http_pending'):
            if type(receipt.get(key)) is not int or receipt[key] < 0:
                raise VerificationError('Native save counters are invalid')
        for key in ('initialized', 'processing', 'offline'):
            if type(receipt.get(key)) is not bool:
                raise VerificationError('Native save flags are invalid')
        if receipt.get('save_state') not in ('saved', 'saving'):
            raise VerificationError('Native save state is invalid')
        required = minimum_applied_version
        if fence is not None:
            if (not isinstance(fence, dict) or fence.get('signature') != receipt['signature']
                    or ('contract' in fence and fence.get('contract') != contract)
                    or type(fence.get('before_applied_version')) is not int or fence['before_applied_version'] < 0
                    or type(fence.get('requires_ack')) is not bool):
                raise VerificationError('Native save fence is invalid')
            required = max(required or 0, fence['before_applied_version'] + int(fence['requires_ack']))
        if required is not None and (type(required) is not int or required < 0):
            raise VerificationError('Native save version floor is invalid')
        return (receipt['initialized'] and not receipt['pending'] and not receipt['ordered_pending']
                and not receipt['processing'] and not receipt['offline'] and not receipt['http_pending']
                and receipt['save_state'] == 'saved'
                and (required is None or receipt['applied_version'] >= required))

    @staticmethod
    def needs_native_persistence(before, after):
        """Fields absent or truncated in CLI raw require a fresh native witness."""
        left = {n['id']:n for n in before['nodes']}
        for node in after['nodes']:
            prior = left.get(node['id'], {})
            if not prior:
                continue
            if node.get('kind') == 'connector':
                if any(not equivalent(prior.get(k), node.get(k)) for k in ('caption_width', 'caption_size_mode')):
                    return True
                font = node.get('caption_font_size')
                if (not equivalent(prior.get('caption_font_size'), font) and finite_number(font)
                        and font != math.trunc(font)):
                    return True
                if (node.get('shape') == 'curve' and not equivalent(prior.get('points'), node.get('points'))):
                    return True
        alpha_before, alpha_after = before.get('render_alpha') or {}, after.get('render_alpha') or {}
        return any(not Runner.alpha_equivalent({ident:alpha_before[ident]}, {ident:alpha_after[ident]})
                   for ident in alpha_before.keys() & alpha_after.keys())

    def settle(self, expected, expected_alpha=None, minimum_stable_seconds=0, expected_endpoints=None, save_fence=None):
        with self.time_budget(self.timeout):
            return self._settle(expected, expected_alpha, minimum_stable_seconds, expected_endpoints, save_fence)

    def _settle(self, expected, expected_alpha, minimum_stable_seconds, expected_endpoints, save_fence):
        deadline = self.deadline
        self.last_save_deadline = deadline
        stable_since = None
        while time.monotonic() < deadline:
            current = self.editor({'kind': 'inspect'})
            self.require_time()
            if not equivalent(current['nodes'], expected):
                raise VerificationError('Page changed during save verification')
            if expected_alpha is not None and not self.alpha_equivalent(current.get('render_alpha'), expected_alpha):
                raise VerificationError('Rendering alpha changed during save verification')
            if expected_endpoints is not None and not equivalent(current.get('line_endpoints'), expected_endpoints):
                raise VerificationError('Native line endpoints changed during save verification')
            if (current.get('seq') == current.get('savedSeq') and current.get('seq') is not None
                    and self.native_save_ready(current, save_fence)):
                try:
                    raw, name = self.export()
                    self.require_time()
                    if self.server_equivalent(projection(raw), expected, current.get('object_bounds')):
                        if stable_since is None:
                            stable_since = time.monotonic()
                        if time.monotonic() - stable_since >= minimum_stable_seconds:
                            self.last_saved_state = current
                            self.last_save_evidence = {'fence':save_fence, 'native_save':current.get('native_save'), 'raw':name}
                            return raw, name
                    else:
                        stable_since = None
                except NotReady:
                    stable_since = None
            else:
                stable_since = None
            time.sleep(self.transport_timeout(1))
        raise VerificationError('Save/readback did not converge; write was not retried')

    @staticmethod
    def server_equivalent(raw_nodes, page_nodes, group_bounds=None):
        # CLI raw omits the two Bezier controls; do not invent them from a box.
        # Edited curves also require a fresh-page native readback below.
        left, right = copy.deepcopy(raw_nodes), copy.deepcopy(page_nodes)
        if group_bounds is not None and any(n.get('kind') == 'group' for n in right):
            try:
                canonical = canonical_group_projection(right, group_bounds)
                groups = {n['id']:n for n in canonical if n.get('kind') == 'group'}
                for node in right:
                    if node['id'] in groups and any(not finite_number(node.get(k))
                            or abs(node[k]-groups[node['id']][k]) > 1e-3 for k in ('x','y','width','height')):
                        return False
                for node in left:
                    if node.get('kind') == 'group' and node['id'] in groups:
                        if (any(not finite_number(node.get(k)) for k in ('x','y','width','height'))
                                or node['width'] < 0 or node['height'] < 0):
                            return False
                        node.update({k:groups[node['id']][k] for k in ('x','y','width','height')})
            except VerificationError:
                return False
        raw_lookup = {n['id']: n for n in left}
        for node in right:
            if node.get('kind') == 'connector':
                raw_font = raw_lookup.get(node['id'], {}).get('caption_font_size')
                if caption_raw_font_equivalent(raw_font, node.get('caption_font_size')):
                    node['caption_font_size'] = raw_font
        for nodes in (left, right):
            for node in nodes:
                if node.get('kind') == 'connector':
                    for field in ('caption_width', 'caption_size_mode'):
                        if field not in raw_lookup.get(node['id'], {}):
                            node.pop(field, None)
                if node.get('kind') == 'connector' and node.get('shape') == 'curve':
                    node.pop('points', None)
        return equivalent(left, right)

    @staticmethod
    def group_cache_evidence(raw, state):
        lookup = {n['id']:n for n in projection(raw)}
        geometry = ('x','y','width','height')
        return [{'id':n['id'], 'normalization':'native_derived_group_bounds_cache',
                 'raw_bounds':{k:lookup[n['id']][k] for k in geometry},
                 'native_bounds':{k:n[k] for k in geometry},
                 'member_bounds':{i:state['object_bounds'][i] for i in n['children']}}
                for n in state['nodes'] if n.get('kind') == 'group' and n['id'] in lookup
                and any(abs(n[k]-lookup[n['id']][k]) > 1e-3 for k in geometry)]

    @staticmethod
    def raw_group_cache_changes(before, after):
        """Identify cache-only candidates; native evidence must still confirm them."""
        left, right = ({n['id']:n for n in raw['nodes']} for raw in (before,after))
        if (left.keys()!=right.keys() or len(left)!=len(before['nodes']) or len(right)!=len(after['nodes'])):
            return []
        geometry = ('x','y','width','height')
        receipts = []
        strict = lambda value: json.dumps(value,sort_keys=True)
        for ident in left:
            old,new = left[ident],right[ident]
            if strict(old) == strict(new):
                continue
            if (old.get('type')!='group' or new.get('type')!='group' or old.get('angle',0)!=0
                    or strict({k:v for k,v in old.items() if k not in geometry})!=strict({k:v for k,v in new.items() if k not in geometry})
                    or any(not finite_number(n.get(k)) for n in (old,new) for k in geometry)
                    or any(n[k]<0 for n in (old,new) for k in ('width','height'))):
                return []
            receipts.append({'id':ident,'normalization':'delayed_native_group_bounds_cache',
                             'saved_bounds':{k:old.get(k) for k in geometry},
                             'latest_bounds':{k:new[k] for k in geometry}})
        return receipts

    @staticmethod
    def verified_group_cache_catchup(before, after, state):
        """Accept only delayed server cache updates to the observed native union."""
        receipts = Runner.raw_group_cache_changes(before,after)
        if not receipts:
            return []
        try:
            canonical = {n['id']:n for n in canonical_group_projection(state['nodes'],state.get('object_bounds'))}
        except VerificationError:
            return []
        geometry = ('x','y','width','height')
        for receipt in receipts:
            native = canonical.get(receipt['id'],{})
            if native.get('kind')!='group' or any(abs(receipt['latest_bounds'][k]-native[k])>1e-3 for k in geometry):
                return []
            receipt['native_bounds'] = {k:native[k] for k in geometry}
        if not Runner.server_equivalent(projection(after),state['nodes'],state.get('object_bounds')):
            return []
        return receipts

    def reopen_verified(self, saved_raw, expected, expected_alpha=None, expected_endpoints=None, binding_ids=None):
        with self.time_budget(self.timeout):
            return self._reopen_verified(saved_raw, expected, expected_alpha, expected_endpoints, binding_ids)

    def _reopen_verified(self, saved_raw, expected, expected_alpha, expected_endpoints, binding_ids):
        self.complete_page(False, 'saved_reopen')
        self.open_page()
        state = self.hydrate(saved_raw)
        if not equivalent(state['nodes'], expected):
            self.write('reopen-mismatch.json', state)
            raise VerificationError('Fresh-page native readback differs from the saved edit')
        if expected_alpha is not None and not self.alpha_equivalent(state.get('render_alpha'), expected_alpha):
            self.write('reopen-alpha-mismatch.json', state)
            raise VerificationError('Fresh-page rendering alpha differs from the saved edit')
        if expected_endpoints is not None and not equivalent(state.get('line_endpoints'), expected_endpoints):
            self.write('reopen-endpoints-mismatch.json', state)
            raise VerificationError('Fresh-page native line endpoints differ from the saved state')
        self.verify_native_bindings(state, binding_ids or set())
        self.enter_editor(state)
        return state

    @staticmethod
    def alpha_equivalent(left, right):
        if not isinstance(left, dict) or not isinstance(right, dict) or left.keys()!=right.keys():
            return False
        for ident in left:
            if left[ident].keys()!=right[ident].keys():
                return False
            if any(not math.isclose(left[ident][component], right[ident][component], rel_tol=0, abs_tol=1e-6)
                   for component in left[ident]):
                return False
        return True

    @staticmethod
    def verify_render_alpha(before, after, op):
        left, right = before.get('render_alpha'), after.get('render_alpha')
        if left is None or right is None:
            raise VerificationError('Native rendering alpha evidence is missing')
        for state, values in ((before,left),(after,right)):
            if not isinstance(values,dict) or set(values)!={n['id'] for n in state.get('nodes',[])}:
                raise VerificationError('Native rendering alpha does not cover the full object set')
        owned = {k.removesuffix('_color') for k in op.get('style', {}) if k.endswith('_color')} if op['kind']=='style' else set()
        if any(right.get(op.get('id'),{}).get(component)!=1 for component in owned):
            raise VerificationError('Requested color alpha is missing or transparent')
        for ident in left.keys() & right.keys():
            for component in left[ident].keys() | right[ident].keys():
                if ident == op.get('id') and component in owned:
                    if right[ident].get(component) != 1:
                        raise VerificationError('Requested color became transparent')
                elif ident == op.get('id') and op['kind']=='caption' and component=='text':
                    if component not in left[ident] or component not in right[ident]:
                        continue
                    if not math.isclose(left[ident][component], right[ident][component], rel_tol=0, abs_tol=1e-6):
                        raise VerificationError('Caption edit changed text alpha')
                elif not Runner.alpha_equivalent({ident:{component:left[ident][component]}} if component in left[ident] else {ident:{}},
                                                 {ident:{component:right[ident][component]}} if component in right[ident] else {ident:{}}):
                    raise VerificationError('Unrequested rendering alpha changed on object ' + ident)
        if op['kind']=='connect':
            added = right.keys() - left.keys()
            for ident in added:
                if op.get('template_id'):
                    if not Runner.alpha_equivalent({ident:right[ident]}, {ident:left[op['template_id']]}):
                        raise VerificationError('Connection changed template rendering alpha')
                elif right[ident].get('border') != 1:
                    raise VerificationError('First connection is transparent')

    @staticmethod
    def affected_bindings(before, after, op):
        if op['kind'] not in ('move', 'resize', 'anchors', 'reconnect', 'connect', 'append') and op['kind'] not in ALIGN_MODES:
            return set()
        targets = set(op.get('ids', [])) | ({op['id']} if op.get('id') else set())
        for node in before:
            if node['id'] in targets:
                targets.update(node.get('children', []))
        if op['kind'] in ('connect', 'append'):
            targets.update({n['id'] for n in after} - {n['id'] for n in before})
        return {n['id'] for n in after if n.get('kind') == 'connector'
                and (n.get('start_id') or n.get('end_id'))
                and (n['id'] in targets or n.get('start_id') in targets or n.get('end_id') in targets)}

    @staticmethod
    def verify_native_bindings(state, ids):
        """Compare native attachment points, not only a previous endpoint copy."""
        if not ids:
            return
        records = {item.get('id'): item for item in state.get('binding_geometry', [])}
        nodes = {item['id']: item for item in state['nodes']}
        endpoints = state.get('line_endpoints') or {}
        for ident in ids:
            record, node = records.get(ident, {}), nodes.get(ident, {})
            if record.get('valid') is not True:
                raise VerificationError('Native attachment evidence is missing or invalid: ' + ident)
            for side in ('start', 'end'):
                if not node.get(side + '_id'):
                    continue
                evidence = record.get(side, {})
                actual, expected = evidence.get('actual'), evidence.get('expected')
                if (evidence.get('valid') is not True or not isinstance(actual, dict)
                        or not isinstance(expected, dict) or set(actual) != {'x', 'y'} or set(expected) != {'x', 'y'}
                        or not all(finite_number(point[axis]) for point in (actual, expected) for axis in ('x', 'y'))
                        or any(abs(actual[axis] - expected[axis]) > .02 for axis in ('x', 'y'))
                        or not point_equivalent(actual, endpoints.get(ident, {}).get(side))):
                    raise VerificationError('Native line does not meet its actual attachment point: ' + ident + ':' + side)

    @staticmethod
    def verify_group_world(before, after, op):
        nodes = {n['id']:n for n in before['nodes']}
        selected = set(op.get('ids', [])) | ({op['id']} if op.get('id') else set())
        groups = {ident for ident in selected if nodes.get(ident, {}).get('kind') == 'group'}
        groups.update(nodes[ident]['parent_id'] for ident in selected if ident in nodes and nodes[ident].get('parent_id'))
        if not groups or op['kind'] in ('group', 'ungroup', 'delete', 'undo'):
            return set()
        members = {member for ident in groups for member in nodes.get(ident, {}).get('children', [])}
        left, right = before.get('world_geometry') or {}, after.get('world_geometry') or {}
        moving = selected | {member for ident in selected if ident in groups for member in nodes[ident].get('children', [])}
        for ident in members:
            a, b = left.get(ident), right.get(ident)
            if (not isinstance(a, dict) or not isinstance(b, dict)
                    or set(a) != {'x','y','width','height','angle'} or set(b) != set(a)
                    or not all(finite_number(value) for geometry in (a,b) for value in geometry.values())):
                raise VerificationError('Group member world-coordinate evidence is missing: ' + ident)
            if op['kind'] == 'move' and ident in moving:
                expected = {**a, 'x':a['x']+op['dx'], 'y':a['y']+op['dy']}
                if any(abs(b[key] - expected[key]) > 1e-6 for key in expected):
                    raise VerificationError('Group member did not preserve its world-coordinate displacement: ' + ident)
            elif ident not in selected:
                # A selected group's binding line may reroute when a member
                # moves. All other siblings must retain their world geometry.
                if nodes.get(ident, {}).get('kind') == 'connector' and ident in Runner.affected_bindings(before['nodes'], after['nodes'], op):
                    continue
                if any(abs(b[key] - a[key]) > 1e-6 for key in a):
                    raise VerificationError('Unrequested group member world position or size changed: ' + ident)
        return members

    def complete_page(self, keep, reason):
        # Page cleanup has its own bounded budget. An exhausted save budget
        # cannot prevent a read-only witness or a confirmed writer from closing.
        previous = getattr(self, 'deadline', None)
        self.deadline = None
        try:
            with self.time_budget(min(getattr(self, 'cleanup_timeout', self.timeout), 45)):
                return self._complete_page(keep, reason)
        finally:
            self.deadline = previous

    def _complete_page(self, keep, reason):
        if not self.task:
            return
        record = {'task_id': self.task, 'tab_id': self.tab, 'reason': reason,
                  'requested_action': 'release' if keep else 'close', 'status': 'pending'}
        self.report.setdefault('cleanup_receipts', []).append(record)
        try:
            response = self.call('/v2/tasks/' + self.task + '/complete', {'keep': keep})
            if isinstance(response, dict):
                record['receipt'] = {key: response[key] for key in
                                     ('taskId', 'state', 'keep', 'closed', 'released', 'unknownResult', 'retainedAsUserTabs')
                                     if key in response}
            if (not isinstance(response, dict) or response.get('state') != 'completed'
                    or response.get('taskId') != record['task_id']
                    or response.get('keep') is not keep or response.get('unknownResult')
                    or not isinstance(response.get('closed'), int) or isinstance(response.get('closed'), bool)
                    or not isinstance(response.get('released'), int) or isinstance(response.get('released'), bool)
                    or response['closed'] < 0 or response['released'] < 0
                    or (response['closed'] if keep else response['released']) != 0
                    or (record['tab_id'] is not None and (response['released'] if keep else response['closed']) != 1)):
                raise VerificationError('Page completion did not confirm its requested close or release')
            record['status'] = 'confirmed'
            record['page_status'] = 'released' if keep else 'closed'
            self.report['released_tab'] = self.tab if keep else None
            self.report['page_status'] = record['page_status']
        except Exception as error:
            record.update(status='unknown', page_status='unknown', error=type(error).__name__)
            self.report.update(page_status='unknown', cleanup='Page close or release was not confirmed; use the recorded own-page identity')
            raise
        finally:
            # Tokens are deliberately never recorded. A terminal completion
            # timeout cannot authorize reacquiring the possibly released page.
            self.token = self.task = self.tab = None

    def open_page(self):
        with self.time_budget(self.timeout):
            return self._open_page()

    def verify_document(self, url):
        target = dict(self.request, document_url=url)
        validate_target(target)
        response = self.command(['docs', '+fetch', '--doc', url, '--detail', 'with-ids', '--as', 'user'])
        identity = validate_document_identity(target, response)
        expected = getattr(self, 'document_identity', None)
        if expected and any(identity[k] != expected[k] for k in ('docx_token', 'whiteboard_token', 'block_id')):
            raise VerificationError('Redirected route resolves to a different document or whiteboard')
        self.report.setdefault('document_routes', []).append(dict(document_url=url, **identity))
        return identity

    def wait_for_selector(self, base, selector, stage, page=None):
        """Wait for one page element in bounded slices of the shared loading deadline.

        The proxy answers 408 WAIT_TIMEOUT when a slice ends without a match.
        Only that answer is retried, and only while the caller's absolute
        deadline has time left; without such a deadline the single 15-second
        wait is kept. Other proxy or transport errors propagate unchanged.
        A failed wait leaves `load_waiting_for` (the stage) and the attempts made so far on
        the page record; a successful wait clears the stage marker.
        """
        attempts = 0
        if isinstance(page, dict):
            page['load_waiting_for'] = stage
        while True:
            remaining = self.require_time()
            slice_ms = 15000 if remaining is None else max(250, min(15000, int(remaining * 1000)))
            attempts += 1
            if attempts > 1 and isinstance(page, dict):
                page.setdefault('load_wait_attempts', {})[stage] = attempts
            try:
                result = self.call(base + '/wait', {'selector': selector, 'timeoutMs': slice_ms})
            except urllib.error.HTTPError as error:
                code = read_proxy_error_code(error)
                if error.code != 408 or code != 'WAIT_TIMEOUT' or remaining is None:
                    raise
                deadline = getattr(self, 'deadline', None)
                if deadline is None or deadline - time.monotonic() <= 0:
                    raise VerificationError(
                        'Document page element did not appear before the loading deadline: ' + stage) from error
                continue
            if isinstance(page, dict):
                page.pop('load_waiting_for', None)
            return result

    def _open_page(self):
        self.document_identity = self.verify_document(self.request['document_url'])
        session = self.call('/v2/tasks', {}, auth=False)
        self.token, self.task = session['taskToken'], session['taskId']
        page = {'task_id': self.task, 'tab_id': None, 'open_status': 'creating'}
        self.report.setdefault('pages', []).append(page)
        target = self.call('/v2/tabs', {'url': self.request['document_url'], 'background': True})
        self.tab = target['targetId']
        page.update(tab_id=self.tab, open_status='created')
        base = '/v2/tabs/' + self.tab
        if self.request.get('section_id'):
            # Click only an actual document-outline link observed in this page.
            selector = 'a[href="#' + self.request['section_id'] + '"]'
            self.wait_for_selector(base, selector, 'outline_link', page)
            self.call(base + '/click', {'selector': selector})
        selector = '.whiteboard-canvas-container'
        if self.request.get('block_id'):
            block = '[data-record-id="' + self.request['block_id'] + '"]'
            self.wait_for_selector(base, block, 'board_block', page)
            self.call(base + '/eval', {'expression': 'document.querySelector(' + json.dumps(block) + ').scrollIntoView({block:"center"})'})
            selector = block + ' .whiteboard-canvas-container'
        self.wait_for_selector(base, selector, 'board_canvas', page)
        route = self.call(base + '/eval', {'expression': '({origin:location.origin,href:location.href})'}).get('value')
        if not isinstance(route, dict) or route.get('origin') != urlparse(self.request['document_url']).scheme + '://' + urlparse(self.request['document_url']).netloc:
            raise VerificationError('Document navigation changed the requested origin')
        self.page_document_url = route.get('href')
        self.document_identity = self.verify_document(self.page_document_url)
        page.update(open_status='ready', document_url=self.page_document_url)

    def hydrate(self, raw, minimum_applied_version=None):
        with self.time_budget(self.timeout):
            return self._hydrate(raw, minimum_applied_version)

    def load_editor(self, raw, enter=False):
        """Loading and actual native entry share the configured bounded phase."""
        with self.time_budget(self.timeout):
            state = self.hydrate(raw)
            if enter:
                state = self.enter_editor(state)
            return state

    def record_entry_diagnostic(self, stage, state=None, detail=None):
        report = getattr(self, 'report', None)
        if not isinstance(report, dict):
            self.report = report = {}
        now = time.monotonic()
        record = {'stage':stage}
        started = getattr(self, 'entry_started_at', None)
        previous = getattr(self, 'entry_previous_at', None)
        if started is not None:
            record['elapsed_ms'] = max(0, round((now - started) * 1000))
            if previous is not None:
                record['since_previous_ms'] = max(0, round((now - previous) * 1000))
            self.entry_previous_at = now
        if isinstance(state, dict):
            for key in ('can_edit', 'resources_loaded', 'entered', 'entry_invoked'):
                if key in state:
                    record[key] = state[key]
        if isinstance(detail, dict):
            for key in ('clicked', 'reason', 'count', 'text', 'menu_option_selected',
                        'menu_option', 'click_method', 'menu_click_method',
                        'control_render_capture', 'menu_render_capture',
                        'ready_wait_ms'):
                if key in detail:
                    record[key] = detail[key]
        if record.get('stage') in ('document_mode_switch_error', 'native_entry_error'):
            if isinstance(detail, BaseException):
                record['error_type'] = type(detail).__name__
                record['error'] = str(detail)[:240]
                mode_stage = getattr(detail, 'mode_stage', None)
                if isinstance(mode_stage, str):
                    record['mode_stage'] = mode_stage
                proxy_code = getattr(detail, 'proxy_error_code', None)
                if isinstance(proxy_code, str):
                    record['proxy_error_code'] = proxy_code
                coordinates = getattr(detail, 'mode_coordinates', None)
                if isinstance(coordinates, dict):
                    record['mode_coordinates'] = coordinates
        report.setdefault('editor_entry', []).append(record)

    def enter_editor(self, state=None):
        """Enable document editing, call native entry once, then observe state."""
        with self.time_budget(self.timeout):
            self.entry_started_at = time.monotonic()
            self.entry_previous_at = self.entry_started_at
            invoked = False
            render_requested = False
            mode_checked = False
            mode_clicked = False
            mode_waits = 0
            entry_waits = 0
            while True:
                self.require_time()
                if state is None:
                    state = self.editor({'kind':'inspect'})
                    self.require_time()
                self.record_entry_diagnostic('native_state', state)
                if state.get('resources_loaded') is False:
                    if not render_requested:
                        # A background tab can pause its first frame until capture.
                        render_requested = True
                        self.screenshot(timeout=self.transport_timeout(5))
                        self.require_time()
                        state = None
                        continue
                    time.sleep(self.transport_timeout(0.25))
                    state = None
                    continue
                if state.get('resources_loaded') is not True:
                    raise VerificationError('Editor resource-loading evidence is unavailable')
                if state.get('entered') is True:
                    if state.get('can_edit') is not True:
                        if state.get('can_edit') is False and entry_waits < 8:
                            entry_waits += 1
                            time.sleep(self.transport_timeout(0.25))
                            state = None
                            continue
                        reason = 'denied' if state.get('can_edit') is False else 'unavailable'
                        raise VerificationError('Editor edit permission is ' + reason)
                    return state
                if state.get('can_edit') is not True and not mode_checked:
                    mode_checked = True
                    try:
                        mode = self.ensure_document_edit_mode()
                    except Exception as error:
                        self.record_entry_diagnostic('document_mode_switch_error', detail=error)
                        if getattr(error, 'mode_stage', None) == 'select_document_edit_menu':
                            try:
                                self.require_time()
                                observed = self.editor({'kind':'inspect'})
                                self.require_time()
                                self.record_entry_diagnostic('post_mode_timeout_state', observed)
                            except Exception as observation_error:
                                self.record_entry_diagnostic(
                                    'post_mode_timeout_state_unavailable',
                                    detail=observation_error)
                        raise
                    value = mode.get('value') if isinstance(mode, dict) else None
                    self.record_entry_diagnostic('document_mode_switch', detail=value)
                    if isinstance(value, dict) and value.get('clicked') is True:
                        if value.get('menu_option_selected') is not True:
                            raise VerificationError('Document edit mode menu selection was not confirmed')
                        mode_clicked = True
                        state = None
                        continue
                if mode_clicked and state.get('can_edit') is not True and not invoked and mode_waits < 8:
                    mode_waits += 1
                    time.sleep(self.transport_timeout(0.25))
                    state = None
                    continue
                if not invoked:
                    try:
                        state = self.editor({'kind':'enter'})
                    except Exception as error:
                        self.record_entry_diagnostic('native_entry_error', detail=error)
                        raise
                    self.record_entry_diagnostic('native_entry_result', state)
                    invoked = True
                    self.require_time()
                    continue
                time.sleep(self.transport_timeout(0.25))
                state = None

    def _hydrate(self, raw, minimum_applied_version):
        if any(len(n.get('connector', {}).get('captions', {}).get('data', [])) > 1 for n in raw['nodes']):
            raise VerificationError('Native editor exposes only the first imported caption; use raw read-only inspection to preserve additional text')
        deadline = self.deadline
        attempt = 0
        while time.monotonic() < deadline:
            state = self.editor({'kind':'inspect'})
            self.require_time()
            attempt += 1
            self.write(f'prewrite-browser-{self.index:03d}-{attempt:03d}.json', state)
            try:
                latest, name = self.export()
                self.require_time()
            except NotReady:
                time.sleep(self.transport_timeout(1))
                continue
            if not equivalent(projection(latest), projection(raw)):
                catchup = self.verified_group_cache_catchup(raw,latest,state)
                if not catchup:
                    if not self.raw_group_cache_changes(raw,latest):
                        raise VerificationError('Server changed while loading the target; reread before submitting edits')
                    # A first inspect can still be empty while the cache has
                    # caught up. Wait for native proof; do not accept it yet.
                    time.sleep(self.transport_timeout(1))
                    continue
                state['server_group_cache_catchup'] = catchup
                self.write(f'group-cache-catchup-{self.index:03d}.json',
                           {'latest_raw':name,'normalizations':catchup})
            if (self.server_equivalent(projection(latest), state['nodes'], state.get('object_bounds'))
                    and state.get('seq') == state.get('savedSeq')
                    and self.native_save_ready(state, minimum_applied_version=minimum_applied_version)):
                state['group_cache_normalizations'] = self.group_cache_evidence(latest, state)
                return state
            time.sleep(self.transport_timeout(1))
        raise VerificationError('Document board and CLI snapshot did not converge before writing; inspect prewrite-browser evidence')

    def confirm_native_persistence(self, saved_raw, expected, number, binding_ids=None):
        """Keep the writer alive until a separate saved page witnesses hidden fields."""
        remaining = self.last_save_deadline - time.monotonic()
        if remaining <= 0:
            raise VerificationError('Native persistence confirmation exceeded the save deadline')
        folder = f'native-save-witness-{number:03d}'
        request = {k:self.request[k] for k in ('document_url', 'docx_token', 'whiteboard_token', 'section_id', 'block_id') if k in self.request}
        request['operations'] = []
        reader = Runner(request, self.output / folder, self.proxy, timeout=remaining)
        reader.deadline = self.last_save_deadline
        reader.cleanup_timeout = min(self.timeout, 45)
        witness = None
        try:
            reader.open_page()
            remaining = self.last_save_deadline - time.monotonic()
            if remaining <= 0:
                raise VerificationError('Native persistence confirmation exceeded the save deadline')
            reader.timeout = min(reader.timeout, remaining)
            receipt = self.last_saved_state.get('native_save') or {}
            floor = receipt.get('applied_version')
            state = reader.hydrate(saved_raw, minimum_applied_version=floor)
            if (not equivalent(state['nodes'], expected['nodes'])
                    or not self.alpha_equivalent(state.get('render_alpha'), expected.get('render_alpha'))
                    or not equivalent(state.get('line_endpoints'), expected.get('line_endpoints'))):
                raise VerificationError('Fresh native persistence witness differs; save remains unknown')
            self.verify_native_bindings(state, binding_ids or set())
            if time.monotonic() >= self.last_save_deadline:
                raise VerificationError('Native persistence confirmation exceeded the save deadline')
            reader.report['status'] = 'readonly_verified'
            witness = {'status':'confirmed', 'minimum_applied_version':floor, 'native_save':state.get('native_save')}
            try:
                reader.write('fresh-native.json', state)
                witness['inspect'] = folder + '/fresh-native.json'
            except Exception as error:
                witness['inspect_error'] = type(error).__name__
            return witness
        finally:
            errors = []
            identity = {'witness':folder, 'task_id':reader.task, 'tab_id':reader.tab}
            try:
                reader.close()
            except Exception as error:
                errors.append(dict(identity, stage='close', error=type(error).__name__))
            if reader.report.get('report_write_status') == 'failed':
                errors.append(dict(identity, stage='result_write', error=reader.report.get('report_write_error')))
            self.report.setdefault('pages', []).extend(reader.report.get('pages', []))
            self.report.setdefault('cleanup_receipts', []).extend(reader.report.get('cleanup_receipts', []))
            if errors:
                self.report.setdefault('witness_cleanup_errors', []).extend(errors)
                if witness is not None:
                    witness['cleanup_errors'] = errors

    def run(self):
        self.phase = 'preflight'
        try:
            return self._run()
        except Exception:
            self.report.update(status='unverified', failure_phase=self.report.get('failure_phase') or self.phase)
            if not self.report.get('steps'):
                self.report.update(save_status='not_written', verification_status='failed')
            raise

    def _run(self):
        validate_request_operations(self.request)
        self.phase = 'initial_read'
        raw, name = self.export()
        self.report['initial_raw'] = name
        self.phase = 'initial_load'
        self.open_page()
        self.load_editor(raw, enter=bool(self.request.get('operations') or self.request.get('capture_preview')))
        previous_delete = None
        operations = [None, *self.request.get('operations', [])]
        for index, op in enumerate(operations):
            if op is None:
                self.phase = 'initial_read'
                state = self.editor({'kind': 'inspect'})
                raw, name = self.settle(state['nodes'], state['render_alpha'])
                self.report['initial_nodes'] = state['nodes']
                self.write('inspect-000.json', state)
                self.report['initial_inspect'] = 'inspect-000.json'
                continue
            step = {'operation': op, 'save_status': 'not_written',
                    'verification_status': 'pending', 'failure_phase': None, 'execution_status': 'not_started'}
            self.report['steps'].append(step)
            number = len(self.report['steps'])
            phase = 'preflight'
            try:
                state = self.editor({'kind': 'inspect'})
                if state.get('entered') is False and op['kind'] != 'undo':
                    self.enter_editor(state)
                    state = self.editor({'kind': 'inspect'})
                raw, name = self.settle(state['nodes'], state['render_alpha'])
                if getattr(self, 'last_saved_state', state).get('entered') is False and op['kind'] != 'undo':
                    self.enter_editor(self.last_saved_state)
                    state = self.editor({'kind': 'inspect'})
                    raw, name = self.settle(state['nodes'], state['render_alpha'])
                step['before_raw'] = name
                actual = dict(op)
                reject_nested_groups(state['nodes'], op)
                validate_local_operation(state['nodes'], op)
                if op['kind'] in ALIGN_MODES:
                    actual['arrangement_bounds'] = validate_arrangement_bounds(op, state.get('arrangement_bounds'))
                    world = state.get('world_geometry')
                    if not isinstance(world, dict) or any(not isinstance(world.get(i), dict)
                            or set(world[i]) != {'x','y','width','height','angle'}
                            or not all(finite_number(v) for v in world[i].values()) for i in op['ids']):
                        raise VerificationError('Native arrangement world geometry is missing or invalid')
                if op['kind'] == 'undo':
                    if previous_delete is None:
                        raise VerificationError('Undo is only allowed immediately after this session\'s delete')
                    actual['undo_count'] = previous_delete['transaction_count']
                    actual['undo_receipt'] = previous_delete['undo_receipt']
                if (op['kind'] == 'delete' and index + 1 < len(operations)
                        and operations[index + 1].get('kind') == 'undo'):
                    # The page adapter refuses a deletion whose immediate undo is unverified on its build.
                    actual['undo_follows'] = True
                phase = 'execute'
                if op['kind'] == 'connect' and not op.get('template_id'):
                    result = self.create_connection(actual, state, raw, name)
                else:
                    self.uncertain = True
                    step.update(save_status='unknown', execution_status='submitted')
                    result = self.editor(actual, state['nodes'])
                step['execution_status'] = 'returned'
                self.write(f'editor-{number:03d}.json', result)
                delta = differences(state['nodes'], result['nodes'])
                alpha_only = not any(delta.values()) and not self.alpha_equivalent(state['render_alpha'], result['render_alpha'])
                phase = 'save_readback'
                fence = result.get('save_fence')
                if result.get('content_write_started') is True and fence is None:
                    raise VerificationError('Content call lacks its pre-submit native save fence')
                saved_raw, saved = self.settle(result['nodes'], result['render_alpha'], 3 if alpha_only else 0, result['line_endpoints'], save_fence=fence)
                step['save_evidence'] = self.last_save_evidence
                if self.needs_native_persistence(state, result):
                    phase = 'native_persistence'
                    step['native_persistence'] = self.confirm_native_persistence(saved_raw, result, number,
                        self.affected_bindings(state['nodes'], result['nodes'], op))
                # Saving is a fact even if a later protection or reopen fails.
                self.uncertain = False
                step.update(save_status='confirmed', after_raw=saved, diff=delta,
                            before_render_alpha=state['render_alpha'], after_render_alpha=result['render_alpha'],
                            group_cache_normalizations=self.group_cache_evidence(saved_raw, result))
                phase = 'protection'
                arrangement_evidence = None
                if op['kind'] in ALIGN_MODES:
                    if not equivalent(actual['arrangement_bounds'], result.get('arrangement_before_bounds')):
                        raise VerificationError('Native arrangement pre-submit bounds differ from the inspected target')
                    arrangement_evidence = {
                        'before':actual['arrangement_bounds'],
                        'after':validate_arrangement_bounds(op, result.get('arrangement_bounds')),
                        'order':result.get('arrangement_order'),
                        'world_before':{i:state['world_geometry'][i] for i in op['ids']},
                        'world_after':{i:(result.get('world_geometry') or {}).get(i) for i in op['ids']}}
                    step['arrangement_evidence'] = arrangement_evidence
                self.verify_render_alpha(state, result, op)
                world_ids = self.verify_group_world(state, result, op)
                self.verify_group_world(state, self.last_saved_state, op)
                bindings = self.affected_bindings(state['nodes'], result['nodes'], op)
                self.verify_native_bindings(result, bindings)
                self.verify_native_bindings(self.last_saved_state, bindings)
                if op['kind'] == 'curve_point':
                    left, right = state.get('line_endpoints'), result.get('line_endpoints')
                    if not isinstance(left, dict) or not isinstance(right, dict) or left.keys() != right.keys() or any(
                            not point_equivalent(left[i].get(s), right[i].get(s)) for i in left for s in ('start', 'end')):
                        raise VerificationError('Curve point edit changed native endpoints')
                if op['kind'] == 'undo':
                    if not equivalent(result['nodes'], previous_delete['before']):
                        raise VerificationError('Undo did not restore the pre-delete projection')
                else:
                    check_scope(state['nodes'], result['nodes'], op,
                        group_evidence={'before':state.get('object_bounds'), 'after':result.get('object_bounds')},
                        arrangement_evidence=arrangement_evidence)
                step['raw_exceptions'] = check_raw_preservation(previous_delete['raw'] if op['kind'] == 'undo' else raw,
                    saved_raw, {'kind':'undo'} if op['kind'] == 'undo' else op,
                    group_evidence={'before':state.get('object_bounds'), 'after':result.get('object_bounds'),
                                    'native_before':state['nodes'], 'native_after':result['nodes'],
                                    'native_endpoints_before':state.get('line_endpoints',{}),
                                    'native_endpoints_after':result.get('line_endpoints',{}),
                                    'bindings_before':state.get('binding_geometry',[]),
                                    'bindings_after':result.get('binding_geometry',[])},
                    arrangement_evidence=arrangement_evidence)
                # The immediate undo must use the same editor and undo receipt.
                immediate_undo = (op['kind'] == 'delete' and index + 1 < len(operations)
                                  and operations[index + 1].get('kind') == 'undo')
                if immediate_undo:
                    step['reopen_status'] = 'deferred_for_immediate_undo'
                else:
                    phase = 'reopen'
                    reopened = self.reopen_verified(saved_raw, result['nodes'], result['render_alpha'], result['line_endpoints'], bindings)
                    if arrangement_evidence is not None:
                        reopened_bounds = validate_arrangement_bounds(op, reopened.get('arrangement_bounds'))
                        check_scope(state['nodes'], reopened['nodes'], op, arrangement_evidence={
                            **arrangement_evidence, 'after':reopened_bounds,
                            'world_after':{i:(reopened.get('world_geometry') or {}).get(i) for i in op['ids']}})
                        if not equivalent(arrangement_evidence['after'], reopened_bounds):
                            raise VerificationError('Fresh-page native arrangement bounds differ from the saved edit')
                        step['arrangement_reopened_bounds'] = reopened_bounds
                    for ident in world_ids:
                        expected_world, actual_world = result['world_geometry'][ident], reopened.get('world_geometry', {}).get(ident)
                        if not isinstance(actual_world, dict) or set(actual_world) != set(expected_world) or any(
                                not finite_number(actual_world[key]) or abs(actual_world[key] - expected_world[key]) > 1e-3 for key in expected_world):
                            raise VerificationError('Fresh-page group member world geometry differs: ' + ident)
                        if any(abs(actual_world[key]-expected_world[key]) > 1e-6 for key in expected_world):
                            step.setdefault('world_reopen_precision', []).append({'id':ident,'before':expected_world,'reopened':actual_world})
                    self.write(f'reopened-{number:03d}.json', reopened)
                    if reopened.get('server_group_cache_catchup'):
                        step['server_group_cache_catchup'] = reopened['server_group_cache_catchup']
                    step.update(reopen_status='passed', verification_status='passed')
                    if op['kind'] == 'undo':
                        previous_delete['step'].update(verification_status='passed', reopen_status='verified_after_immediate_undo')
                previous_delete = {'before': state['nodes'], 'raw':raw, 'transaction_count': result['transaction_count'],
                                   'undo_receipt':result['undo_receipt'], 'step':step} if op['kind'] == 'delete' else None
            except Exception as error:
                if phase == 'execute' and getattr(error, 'content_write_started', None) is False and not step.get('append_submitted'):
                    step.update(save_status='not_written', execution_status='rejected_before_content_call')
                    self.uncertain = False
                phase = getattr(error, 'failure_phase', phase)
                step.update(verification_status='failed', failure_phase=phase, error=type(error).__name__)
                if previous_delete is not None and previous_delete['step'].get('verification_status') == 'pending':
                    previous_delete['step'].update(verification_status='failed', failure_phase='deferred_reopen')
                self.report.update(status='unverified', failure_phase=phase)
                raise
        self.report['status'] = 'verified'
        if self.request.get('capture_preview'):
            self.observe_saved()

    def create_connection(self, op, state, raw, name):
        """Append exactly one free line, then bind it through the native editor.

        The raw append endpoint cannot refer to pre-existing module IDs. Do not
        re-import those modules or replay an uncertain append to work around it.
        """
        record = self.report['steps'][-1]
        try:
            return self._create_connection(op, state, raw, name, record)
        except Exception as error:
            if record.get('execution_status') == 'not_started':
                error.content_write_started = False
            raise

    def append_once(self, args, before, intended, record):
        """Start once and poll inside one absolute submission/readback budget."""
        phase = 'execute'
        self.uncertain = True
        record.update(save_status='unknown', execution_status='submitted', append_submitted=True)
        try:
            with self.time_budget(self.timeout) as deadline:
                self.command(args)
                self.require_time()
                record['execution_status'] = 'returned'
                phase = 'save_readback'
                while time.monotonic() < deadline:
                    try:
                        latest, name = self.export()
                        self.require_time()
                        mapping = match_append(before, projection(latest), intended)
                        self.require_time()
                        return latest, name, mapping
                    except NotReady:
                        time.sleep(min(1, self.transport_timeout(1)))
                    except VerificationError as error:
                        if 'count has not converged' not in str(error):
                            raise
                        time.sleep(min(1, self.transport_timeout(1)))
                raise VerificationError('Append save/readback did not converge; write was not retried')
        except Exception as error:
            error.failure_phase = phase
            if phase == 'execute' and getattr(error,'content_write_started',None) is False:
                self.uncertain = False
                record.update(save_status='not_written', execution_status='rejected_before_content_call', append_submitted=False)
            elif phase != 'execute':
                error.content_write_started = True
            raise

    def _create_connection(self, op, state, raw, name, record):
        lookup = {n['id']:n for n in state['nodes']}
        start, end = lookup[op['start_id']], lookup[op['end_id']]
        raw_lookup = {n['id']:n for n in raw['nodes']}
        for endpoint in (start, end):
            if raw_lookup[endpoint['id']].get('locked') or endpoint.get('parent_id'):
                raise VerificationError('First connection requires unlocked, ungrouped native modules')
        sx, sy = start['x'] + start['width'], start['y'] + start['height']/2
        ex, ey = end['x'], end['y'] + end['height']/2
        client_id = 'c' + str(uuid.uuid4().int % 1000000000) + ':1'
        payload = {'nodes':[{'id':client_id, 'type':'connector',
            'z_index':max((n.get('z_index',0) for n in raw['nodes'] if not n.get('parent_id')), default=-1)+1,
            'x':min(sx,ex), 'y':min(sy,ey), 'width':abs(ex-sx), 'height':abs(ey-sy),
            'style':{'border_color':'#334155','border_style':'solid','border_width':'narrow'},
            'connector':{'shape':'straight',
                'start':{'position':{'x':sx,'y':sy},'arrow_style':'none'},
                'end':{'position':{'x':ex,'y':ey},'arrow_style':'line_arrow'}}}]}
        step = len(self.report['steps'])
        filename = f'connect-input-{step:03d}.json'
        receipt_name = f'connect-receipt-{step:03d}.json'
        key = str(uuid.uuid4())
        receipt = {'idempotent_token':key, 'before_raw':name, 'operation':op,
                   'status':'prepared', 'content_write_started':False}
        self.write(filename, payload)
        self.write(receipt_name, receipt)
        try:
            latest, after_name, mapping = self.append_once(
                ['whiteboard', '+update', '--whiteboard-token', self.request['whiteboard_token'],
                 '--input_format','raw','--source','@'+filename,'--idempotent-token',key,'--as','user'],
                projection(raw), projection(payload), record)
        except Exception as error:
            receipt.update(status='not_started' if getattr(error,'content_write_started',None) is False else 'result_unknown',
                           content_write_started=False if getattr(error,'content_write_started',None) is False
                           else True if getattr(error,'cli_process_started',False) or getattr(error,'content_write_started',None) is True else None)
            try:
                self.write(receipt_name, receipt)
            except Exception as evidence_error:
                record['receipt_write_error'] = type(evidence_error).__name__
            raise
        ident = mapping[client_id]
        self.uncertain = False
        record.update(save_status='confirmed', append_after_raw=after_name, append_id=ident)
        try:
            check_raw_preservation(raw, latest, {'kind':'append'})
            record['appended_raw_exceptions'] = check_appended_raw(payload, latest, mapping)
        except Exception as error:
            error.failure_phase = 'append_protection'
            raise
        receipt.update(created_id=ident, appended_raw=after_name, status='appended_readback_verified', content_write_started=True)
        try:
            self.write(f'connect-appended-{step:03d}.json', receipt)
        except Exception as error:
            error.failure_phase = 'append_receipt'
            raise
        # Reload only this owned page so a cached pre-append board cannot write.
        self.complete_page(False, 'connection_append_reload')
        self.open_page()
        self.load_editor(latest, enter=True)
        loaded = self.hydrate(latest)
        if loaded.get('entered') is False:
            self.enter_editor(loaded)
            loaded = self.hydrate(latest)
        self.uncertain = True
        record['save_status'] = 'unknown'
        try:
            result = self.editor({'kind':'reconnect','id':ident,
                                  'start_id':op['start_id'],'end_id':op['end_id']}, loaded['nodes'])
        except Exception as error:
            if getattr(error, 'content_write_started', None) is False:
                self.uncertain = False
                record['save_status'] = 'confirmed'
            raise
        return result

    def append(self, filename):
        step = {'operation':{'kind':'append'}, 'save_status':'not_written', 'verification_status':'pending',
                'failure_phase':None, 'execution_status':'not_started'}
        self.report.setdefault('steps', []).append(step)
        self.phase = 'preflight'
        try:
            return self._append(filename, step)
        except Exception as error:
            phase = step.get('failure_phase') or getattr(error,'failure_phase',self.phase)
            step.update(verification_status='failed', failure_phase=phase, error=type(error).__name__)
            self.report.update(status='unverified', failure_phase=phase)
            if step['save_status'] == 'not_written':
                self.report.update(save_status='not_written', verification_status='failed')
            raise

    def _append(self, filename, step):
        validate_target(self.request)
        if self.request.get('operations'):
            raise ValueError('Append is standalone; inspect the saved board in a new editor session before editing')
        payload = validate_append_payload(json.loads(Path(filename).read_text(encoding='utf-8-sig')))
        nodes = payload['nodes']
        ids = [n['id'] for n in nodes]
        raw, name = self.export()
        step['before_raw'] = name
        before = projection(raw)
        if set(ids) & {n['id'] for n in before}:
            raise ValueError('Append IDs collide with existing IDs')
        # The service inserts at z_index and shifts old objects above that slot.
        # Place new roots above all existing roots, retaining their relative order.
        layers = [n.get('z_index',0) for n in raw['nodes'] if not n.get('parent_id')]
        if any(type(z) is not int or z < 0 for z in layers):
            raise VerificationError('Existing root layers must be valid before appending')
        first_layer = max(layers, default=-1)+1
        ordered = sorted(enumerate(nodes), key=lambda pair:(pair[1].get('z_index',0),pair[0]))
        layer_assignment = {}
        for offset, (_, node) in enumerate(ordered):
            node['z_index'] = first_layer+offset
            layer_assignment[node['id']] = node['z_index']
        self.phase = 'initial_load'
        self.open_page()
        original = self.hydrate(raw)
        self.report.update(initial_raw=name, initial_nodes=original['nodes'], append_layer_assignment=layer_assignment)
        self.write('inspect-000.json', original)
        self.report['initial_inspect'] = 'inspect-000.json'
        intended = projection(payload)
        key = str(uuid.uuid4())
        self.phase = 'preflight'
        self.write('append-input.json', payload)
        receipt = {'idempotent_token':key, 'before_raw':name, 'status':'prepared', 'content_write_started':False}
        self.write('append-receipt.json', receipt)
        phase = 'execute'
        try:
            latest, after_name, mapping = self.append_once(
                ['whiteboard', '+update', '--whiteboard-token', self.request['whiteboard_token'], '--input_format', 'raw',
                 '--source', '@append-input.json', '--idempotent-token', key, '--as', 'user'], before, intended, step)
            self.uncertain = False
            step.update(save_status='confirmed', after_raw=after_name, id_mapping=mapping)
            self.report.update(before_raw=name, after_raw=after_name, id_mapping=mapping)
            phase = 'save_receipt'
            receipt.update(status='saved_readback_confirmed', content_write_started=True, id_mapping=mapping)
            self.write('append-receipt.json', receipt)
            phase = 'protection'
            step['raw_exceptions'] = check_raw_preservation(raw, latest, {'kind':'append'})
            step['appended_raw_exceptions'] = check_appended_raw(payload, latest, mapping)
            saved_lookup = {n['id']:n for n in latest['nodes']}
            if any(saved_lookup[mapping[ident]].get('z_index') != layer for ident,layer in layer_assignment.items()):
                raise VerificationError('Appended object layers differ from the planned top insertion')
            phase = 'reopen'
            with self.time_budget(self.timeout):
                self.complete_page(False, 'append_saved_reopen')
                self.open_page()
                fresh = self.hydrate(latest)
                reopened_raw, reopened_name = self.export()
                self.require_time()
                step['reopen_raw'] = reopened_name
                step['reopen_raw_exceptions'] = check_raw_preservation(raw, reopened_raw, {'kind':'append'})
                step['reopen_appended_raw_exceptions'] = check_appended_raw(payload, reopened_raw, mapping)
                self.require_time()
            self.write('reopened-001.json', fresh)
            old_ids = {n['id'] for n in original['nodes']}
            if not equivalent([n for n in fresh['nodes'] if n['id'] in old_ids], original['nodes']):
                raise VerificationError('Fresh-page append changed an original native object')
            old_alpha = {ident:value for ident,value in fresh.get('render_alpha', {}).items() if ident in old_ids}
            if not self.alpha_equivalent(old_alpha, original['render_alpha']):
                raise VerificationError('Fresh-page append changed original rendering alpha')
            added_ids = set(mapping.values())
            if {n['id'] for n in fresh['nodes']} != old_ids | added_ids:
                raise VerificationError('Fresh-page append object IDs do not match the saved mapping')
            for node in nodes:
                ident = mapping[node['id']]
                values = fresh.get('render_alpha', {}).get(ident)
                required = {'border', 'fill'} if node['type'] == 'composite_shape' else {'border'} if node['type'] == 'connector' else {'text'}
                if node.get('text', {}).get('text') or any(caption.get('text') for caption in node.get('connector', {}).get('captions', {}).get('data', [])):
                    required.add('text')
                if (not isinstance(values, dict) or not required <= values.keys()
                        or any(value != 1 for value in values.values())):
                    raise VerificationError('Appended native object has missing or nonopaque rendering alpha: ' + ident)
            bindings = self.affected_bindings(original['nodes'], fresh['nodes'], {'kind':'append'})
            self.verify_native_bindings(fresh, bindings)
            for ident, endpoints in original.get('line_endpoints', {}).items():
                if not equivalent(fresh.get('line_endpoints', {}).get(ident), endpoints):
                    raise VerificationError('Append changed an original native line endpoint')
            step.update(verification_status='passed', reopen_status='passed',
                        diff=differences(original['nodes'], fresh['nodes']), after_render_alpha=fresh['render_alpha'])
            self.report['status'] = 'verified'
            if self.request.get('capture_preview'):
                try:
                    self.enter_editor(fresh)
                    self.observe_saved()
                except Exception as error:
                    self.report.update(visual_status='unavailable', visual_error=type(error).__name__,
                                       visual_reason='Preview entry failed; saved edits were not replayed')
        except Exception as error:
            phase = getattr(error, 'failure_phase', phase)
            if step['save_status'] == 'not_written':
                receipt.update(status='not_started', content_write_started=False)
            elif step['save_status'] == 'unknown':
                receipt.update(status='result_unknown', content_write_started=True if getattr(error,'cli_process_started',False) else None)
            try:
                self.write('append-receipt.json', receipt)
            except Exception as evidence_error:
                step['receipt_write_error'] = type(evidence_error).__name__
            step.update(verification_status='failed', failure_phase=phase, error=type(error).__name__)
            self.report.update(status='unverified', failure_phase=phase)
            raise

    def close(self):
        if self.task:
            try:
                self.complete_page(self.uncertain, 'unknown_writer' if self.uncertain else 'finished')
            except Exception:
                pass
        try:
            self.write('result.json', self.report)
        except Exception as error:
            self.report.update(report_write_status='failed', report_write_error=type(error).__name__)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--request', required=True)
    p.add_argument('--output-dir', required=True)
    p.add_argument('--proxy-url', required=True)
    p.add_argument('--timeout', type=int, default=45)
    p.add_argument('--append-raw', help='Standalone native append; request operations must be empty')
    a = p.parse_args()
    runner = None
    initialization_result = None
    code = 0
    try:
        request = json.loads(Path(a.request).read_text(encoding='utf-8-sig'))
        runner = Runner(request, a.output_dir, a.proxy_url, a.timeout)
        if a.append_raw:
            runner.append(a.append_raw)
        else:
            runner.run()
    except Exception as e:
        details = dict(status='unverified', error=type(e).__name__, reason=str(e) if isinstance(e, (VerificationError, ValueError)) else 'Transport or runtime failure; no automatic write retry')
        if isinstance(e, urllib.error.HTTPError):
            details['http_status'] = e.code
            for key in ('proxy_error_code', 'proxy_endpoint'):
                value = getattr(e, key, None)
                if isinstance(value, str):
                    details[key] = value
        if runner is not None:
            runner.report.update(details)
            if not runner.report.get('failure_phase'):
                runner.report['failure_phase'] = getattr(runner, 'phase', 'preflight')
            if not runner.report.get('steps'):
                runner.report.update(save_status='not_written', verification_status='failed')
        else:
            details.update(steps=[], save_status='not_written', verification_status='failed', failure_phase='preflight')
            destination = Path(a.output_dir)
            # Do not replace an existing run, even when initialization failed.
            try:
                if not destination.exists():
                    destination.mkdir(parents=True, exist_ok=False)
                    (destination / 'result.json').write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding='utf-8')
                    initialization_result = str(destination / 'result.json')
            except Exception as report_error:
                details.update(report_write_status='failed', report_write_error=type(report_error).__name__)
        code = 1
    finally:
        if runner is not None:
            runner.close()
            if runner.report.get('report_write_status') == 'failed':
                code = 1
    summary = {'status': runner.report['status'] if runner is not None else 'unverified',
               'result': str(Path(a.output_dir) / 'result.json') if runner is not None else initialization_result}
    if runner is None:
        summary['report'] = details
        if details.get('report_write_status') == 'failed':
            summary['report_write_status'] = 'failed'
    elif runner.report.get('report_write_status') == 'failed':
        summary['report_write_status'] = 'failed'
        # Preserve the completed steps in the caller's captured output even if
        # the local report destination has become unwritable.
        summary['report'] = runner.report
    print(json.dumps(summary, ensure_ascii=False))
    return code


if __name__ == '__main__':
    raise SystemExit(main())

