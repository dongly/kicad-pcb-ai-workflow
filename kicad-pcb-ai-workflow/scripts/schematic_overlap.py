#!/usr/bin/env python3
"""Read-only schematic overlap and label-placement screen.

Graphics and text are checked separately because the evidence differs.
KiCad ERC does not report either class; 0/0 ERC says nothing about them.

  1 SHEET_FRAME   sheet boxes overlapping each other or leaving the paper   (file)
  2 OUT_OF_FRAME  items outside the paper                                     (file)
  3 OVER_FRAME    wire/text/symbol outline crossing the worksheet border    (with-sheet SVG + file)
  4 TEXT_PAIR     overlapping text, incl. label/label, ref/value, label/pin (kicad-cli SVG)
  5 SYMBOL_PAIR   component/component overlap, power-symbol overlap, wire crossing a component (Konnect layout JSON)
  6 WIRE_TEXT     wire running through text                                   (file + SVG)
  7 LABEL         label not on a wire interior / text past the wire end      (file + SVG)
  8 DISCRETE_GROUP discrete R/C/L/D circuit cluster no functional frame groups (file + --layout)

Blind spot: the SVG text record carries text only. Symbol bounds come only
from --layout (Konnect get_schematic_layout) for each sheet. Missing coverage
returns INCOMPLETE rather than a misleading NO_OVERLAP_DETECTED. Review page
renders for readability after this conservative geometry screen.
"""
import argparse
import json
import math
import re
import struct
import subprocess
import zlib
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from engineering_gate import local
from npi_common import children, child, value, xy
from schematic_io import blocking, sheets
from schematic_style import PAPER_MM
from schematic_svg_strokes import check_strokes, svg_strokes

LABEL_KINDS = ('label', 'global_label', 'hierarchical_label')
# KiCad stroke font advance per character as a fraction of text height. Only
# used when the SVG record for a label is missing; SVG textLength is exact.
CHAR_FACTOR = 0.8
TEXT_MIN = 0.15      # mm on both axes before a text pair counts as overlapped
WIRE_TEXT_MIN = 0.3  # mm of wire inside a text box
WIRE_SYMBOL_MIN = 0.5
PAIR_MIN = 0.15
SVGNS = '{http://www.w3.org/2000/svg}'
FRAME_CROSS = 0.05   # mm beyond the worksheet inner border before it counts
BAND_SLACK = 1.0     # worksheet art (column numbers, corner marks) lives in this margin band
DISCRETE_PREFIXES = ('R', 'C', 'L', 'D')
FRAME_SLACK = 2.0    # mm a cluster bbox may stick out of a frame and still count as enclosed


def _paper(tree):
    paper = child(tree, 'paper', [])
    name = paper[1] if len(paper) > 1 else None
    nominal = PAPER_MM.get(name)
    if nominal is None:
        return name, None
    return name, (nominal[1], nominal[0]) if 'portrait' in paper else nominal


def wire_segments(tree, buses=False):
    segments = []
    for wire in children(tree, 'wire') + (children(tree, 'bus') if buses else []):
        pts = [(float(v[1]), float(v[2])) for v in children(child(wire, 'pts', []), 'xy')]
        segments += list(zip(pts, pts[1:]))
    return segments


def sheet_rects(tree):
    result = []
    for sheet in children(tree, 'sheet'):
        props = {p[1]: p[2] for p in children(sheet, 'property') if len(p) > 2}
        x, y = xy(sheet)
        size = child(sheet, 'size')
        w, h = (float(size[1]), float(size[2])) if size else (0.0, 0.0)
        result.append((str(props.get('Sheetname', '')), (x, y, x + w, y + h)))
    return result


def runs(segments):
    """Merge collinear touching/overlapping segments into axis intervals."""
    horizontal, vertical = {}, {}
    for (x1, y1), (x2, y2) in segments:
        if abs(y1 - y2) < 1e-6:
            horizontal.setdefault(round(y1, 4), []).append((min(x1, x2), max(x1, x2)))
        elif abs(x1 - x2) < 1e-6:
            vertical.setdefault(round(x1, 4), []).append((min(y1, y2), max(y1, y2)))
    def merge(items):
        out = []
        for lo, hi in sorted(items):
            if out and lo <= out[-1][1] + 1e-6:
                out[-1][1] = max(out[-1][1], hi)
            else:
                out.append([lo, hi])
        return out
    return {k: merge(v) for k, v in horizontal.items()}, {k: merge(v) for k, v in vertical.items()}


def run_at(x, y, merged, tol=1e-3):
    """Return (lo, hi, axis) of the interval strictly containing (x, y)."""
    for axis, table, fixed, moving in ((0, merged[0], y, x), (1, merged[1], x, y)):
        for key, intervals in table.items():
            if abs(fixed - key) > tol:
                continue
            for lo, hi in intervals:
                if lo - tol <= moving <= hi + tol:
                    return lo, hi, axis
    return None


def labels(tree):
    result = []
    for kind in LABEL_KINDS:
        for label in children(tree, kind):
            at = child(label, 'at', [])
            x, y = xy(label)
            angle = float(at[3]) if len(at) > 3 else 0.0
            font = child(child(label, 'effects', []), 'font', [])
            size = child(font, 'size')
            height = float(size[1]) if size else 1.27
            effects = child(label, 'effects', [])
            justify = [str(j) for j in children(effects, 'justify')] if effects is not None else []
            justify = justify[0] if justify else []
            result.append({'kind': kind, 'text': str(label[1]) if len(label) > 1 else '', 'x': x, 'y': y,
                           'angle': angle % 360, 'height': height, 'justify_right': 'right' in justify, 'uuid': str(value(label, 'uuid'))})
    return result


# ---- SVG text records -------------------------------------------------------
def _rotate(point, angle, cx, cy):
    if not angle:
        return point
    a = math.radians(angle)
    dx, dy = point[0] - cx, point[1] - cy
    return (cx + dx * math.cos(a) - dy * math.sin(a), cy + dx * math.sin(a) + dy * math.cos(a))


def _text_box(x, y, length, size, anchor, angle, cx, cy):
    x0 = x - {'start': 0.0, 'middle': length / 2, 'end': length}[anchor]
    corners = [(x0, y - 0.8 * size), (x0 + length, y - 0.8 * size), (x0 + length, y + 0.25 * size), (x0, y + 0.25 * size)]
    corners = [_rotate(c, angle, cx, cy) for c in corners]
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    return (min(xs), min(ys), max(xs), max(ys))


def svg_texts(path):
    """Every invisible <text> record of a kicad-cli SVG as an axis-aligned box in sheet mm."""
    root = ET.parse(str(path)).getroot()
    result = []
    def walk(node, angle, cx, cy):
        transform = node.get('transform', '')
        m = re.match(r'\s*rotate\(\s*(-?[\d.]+)(?:\s+(-?[\d.]+)\s+(-?[\d.]+))?', transform)
        if m:
            angle, cx, cy = float(m.group(1)), float(m.group(2) or 0), float(m.group(3) or 0)
        if node.tag == SVGNS + 'text' and node.get('opacity') == '0':
            result.append({'text': ''.join(node.itertext()), 'x': float(node.get('x')), 'y': float(node.get('y')),
                           'length': float(node.get('textLength', 0)), 'size': float(node.get('font-size', 0)),
                           'anchor': node.get('text-anchor', 'start'), 'angle': angle,
                           'box': _text_box(float(node.get('x')), float(node.get('y')), float(node.get('textLength', 0)),
                                            float(node.get('font-size', 0)), node.get('text-anchor', 'start'), angle, cx, cy)})
        for sub in node:
            walk(sub, angle, cx, cy)
    walk(root, 0.0, 0.0, 0.0)
    # kicad-cli writes some text (symbol fields) more than once with an
    # identical record. Same place, extent and angle is one drawn text.
    unique = {}
    for t in result:
        key = (round(t['x'], 4), round(t['y'], 4), round(t['length'], 4), t['anchor'], round(t['angle'], 3), t['text'])
        unique.setdefault(key, t)
    return list(unique.values())


def export_svg(cli, top, out, with_sheet=False):
    command = [cli, 'sch', 'export', 'svg', '--no-background-color', '-o', str(out), str(top)]
    if not with_sheet:
        command.insert(4, '--exclude-drawing-sheet')
    subprocess.run(command, check=True, capture_output=True)


def svg_map(root, top_stem, trees, folder):
    """Map root-relative sheet path -> exported SVG path. Names follow KiCad: <stem>-<Sheetname>.svg."""
    found = {p.name: p for p in Path(folder).glob('*.svg')}
    result = {}
    for name, tree in trees.items():
        if Path(name).stem == top_stem and top_stem + '.svg' in found:
            result[name] = found[top_stem + '.svg']
        for sheet in children(tree, 'sheet'):
            props = {p[1]: p[2] for p in children(sheet, 'property') if len(p) > 2}
            sub = (local(root, name).parent / (props.get('Sheetfile') or props.get('Sheet file'))).resolve().relative_to(root).as_posix()
            target = top_stem + '-' + str(props.get('Sheetname', '')) + '.svg'
            if sub in trees and target in found:
                result[sub] = found[target]
    return result


# ---- geometry helpers -------------------------------------------------------
def _overlap(a, b):
    return (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))


def _positive(box):
    return box[2] - box[0], box[3] - box[1]


def inside_length(a, b, box):
    """Length of segment a-b clipped to an axis-aligned box (Liang-Barsky)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, a[0] - box[0]), (dx, box[2] - a[0]), (-dy, a[1] - box[1]), (dy, box[3] - a[1])):
        if p == 0:
            if q < 0:
                return 0.0
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return 0.0
    return math.hypot(dx, dy) * (t1 - t0)


def clip_rect(box, limit):
    return (max(box[0], limit[0]), max(box[1], limit[1]), min(box[2], limit[2]), min(box[3], limit[3]))


# ---- checks -----------------------------------------------------------------
def check_frames(tree, name, findings):
    _, paper = _paper(tree)
    rects = sheet_rects(tree)
    for i, (an, a) in enumerate(rects):
        if paper and (a[0] < 0 or a[1] < 0 or a[2] > paper[0] or a[3] > paper[1]):
            findings.append(('SHEET_FRAME', name, 'Sheet "%s" leaves the paper' % an, [round(v, 3) for v in a]))
        for bn, b in rects[i + 1:]:
            ov = _overlap(a, b)
            w, h = _positive(ov)
            if w > PAIR_MIN and h > PAIR_MIN:
                findings.append(('SHEET_FRAME', name, 'Sheet "%s" overlaps sheet "%s"' % (an, bn),
                                 {'overlap_mm': [round(v, 3) for v in ov]}))


def check_out_of_frame(tree, name, findings):
    paper_name, paper = _paper(tree)
    if paper is None:
        findings.append(('OUT_OF_FRAME', name, 'Unknown paper size "%s"; cannot check' % paper_name, None))
        return
    def out(x, y):
        return x < -1e-6 or y < -1e-6 or x > paper[0] + 1e-6 or y > paper[1] + 1e-6
    for kind in ('symbol',) + LABEL_KINDS + ('text', 'text_box', 'junction', 'no_connect'):
        for obj in children(tree, kind):
            if kind == 'symbol':
                ident = str(next((p[2] for p in children(obj, 'property') if len(p) > 2 and p[1] == 'Reference'), value(obj, 'uuid')))
            else:
                ident = str(obj[1]) if len(obj) > 1 else str(value(obj, 'uuid'))
            if out(*xy(obj)):
                findings.append(('OUT_OF_FRAME', name, '%s "%s" anchor outside paper' % (kind, ident), [round(v, 3) for v in xy(obj)]))
    for wire in children(tree, 'wire'):
        for v in children(child(wire, 'pts', []), 'xy'):
            if out(float(v[1]), float(v[2])):
                findings.append(('OUT_OF_FRAME', name, 'Wire endpoint outside paper', [float(v[1]), float(v[2])]))
                break


def drawing_frame(path):
    """(outer, inner) worksheet border rectangles from a with-sheet SVG, or (None, None).

    The worksheet draws one border per page edge plus the title block; the two
    largest axis-aligned paths spanning at least half the page are the outer
    page border and the inner content border.
    """
    try:
        root = ET.parse(str(path)).getroot()
    except (OSError, ET.ParseError, ValueError):
        return None, None
    nums = [float(v) for v in re.findall(r'-?\d+(?:\.\d+)?', root.get('viewBox', ''))]
    if len(nums) < 4 or nums[2] <= 0 or nums[3] <= 0:
        return None, None
    area = nums[2] * nums[3]
    rects = []
    for node in root.iter(SVGNS + 'path'):
        coords = [float(v) for v in re.findall(r'-?\d+(?:\.\d+)?', node.get('d', ''))]
        if len(coords) < 8:
            continue
        xs, ys = coords[0::2], coords[1::2]
        box = (min(xs), min(ys), max(xs), max(ys))
        if (box[2] - box[0]) * (box[3] - box[1]) > 0.5 * area:
            rects.append(box)
    if not rects:
        return None, None
    rects.sort(key=lambda b: -((b[2] - b[0]) * (b[3] - b[1])))
    return rects[0], (rects[1] if len(rects) > 1 else None)


def check_drawing_frame(name, frame, texts, strokes, segments, findings):
    """Report wires, texts and symbol outlines crossing the worksheet inner border.

    Worksheet art (column numbers, corner marks) lives in the margin band
    between the outer and inner border and is exempt; content there is not.
    Returns False when the border could not be measured, so the caller can
    record the sheet as unscreened instead of silently passing it.
    """
    outer, inner = frame
    if not (outer and inner):
        return False
    def beyond(box):
        return (box[0] < inner[0] - FRAME_CROSS or box[1] < inner[1] - FRAME_CROSS
                or box[2] > inner[2] + FRAME_CROSS or box[3] > inner[3] + FRAME_CROSS)
    grown = (outer[0] - BAND_SLACK, outer[1] - BAND_SLACK, outer[2] + BAND_SLACK, outer[3] + BAND_SLACK)
    def art_band(box):
        return box[0] >= grown[0] and box[1] >= grown[1] and box[2] <= grown[2] and box[3] <= grown[3]
    def seg_box(a, b):
        return (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    for t in texts:
        if t['text'].strip() and beyond(t['box']) and not art_band(t['box']):
            findings.append(('OVER_FRAME', name, 'Text "%s" crosses the drawing frame' % t['text'].strip(),
                             {'rule': 'OVER_FRAME.TEXT', 'box': [round(v, 3) for v in t['box']]}))
    for a, b in segments:
        seg = seg_box(a, b)
        if beyond(seg):
            findings.append(('OVER_FRAME', name, 'Wire crosses the drawing frame (%g,%g)-(%g,%g)' % (a[0], a[1], b[0], b[1]),
                             {'rule': 'OVER_FRAME.WIRE', 'segment': [round(v, 3) for v in seg]}))
    for s in strokes:
        if s['kind'] != 'symbol':
            continue
        seg = seg_box(s['a'], s['b'])
        if beyond(seg) and not art_band(seg):
            findings.append(('OVER_FRAME', name, 'Symbol outline crosses the drawing frame (%g,%g)-(%g,%g)' % (s['a'][0], s['a'][1], s['b'][0], s['b'][1]),
                             {'rule': 'OVER_FRAME.SYMBOL'}))
    return True


def functional_frames(tree):
    """Non-electrical graphics usable as functional frames, plus hierarchical sheet boxes."""
    frames = []
    for obj in children(tree, 'rectangle'):
        start, end = child(obj, 'start'), child(obj, 'end')
        if start is None or end is None:
            continue
        x1, y1 = xy(start)
        x2, y2 = xy(end)
        frames.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))
    for obj in children(tree, 'polyline'):
        pts = [(float(v[1]), float(v[2])) for v in children(child(obj, 'pts', []), 'xy')]
        if len(pts) >= 2:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            frames.append((min(xs), min(ys), max(xs), max(ys)))
    frames += [box for _, box in sheet_rects(tree)]
    return frames


def check_discrete_groups(components, frames, name, findings, min_parts=3, gap=12.7):
    """Report a proximity cluster of discrete parts no functional frame encloses.

    R/C/L/D parts and power symbols whose inflated bounds (gap/2 each side)
    chain together form one visible circuit group; with at least min_parts
    discrete members and no enclosing frame that is the 'simple circuit left
    ungrouped' case SKILL rule 2 forbids.
    """
    parts = [(ref, box, lib) for ref, box, lib in components
             if _is_power_symbol(ref, lib) or ref[:1].upper() in DISCRETE_PREFIXES]
    if len(parts) < min_parts:
        return
    slack = gap / 2.0
    inflated = [(i, (box[0] - slack, box[1] - slack, box[2] + slack, box[3] + slack))
                for i, (_, box, _) in enumerate(parts)]
    parent = list(range(len(parts)))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    order = sorted(inflated, key=lambda item: item[1][0])
    for pos, (i, box) in enumerate(order):
        for j, other in order[pos + 1:]:
            if other[0] >= box[2]:
                break
            ov = _overlap(box, other)
            w, h = _positive(ov)
            if w > 0 and h > 0:
                parent[find(i)] = find(j)
    clusters = {}
    for i, item in enumerate(parts):
        clusters.setdefault(find(i), []).append(item)
    for members in clusters.values():
        discrete = [m for m in members if not _is_power_symbol(m[0], m[2])]
        if len(discrete) < min_parts:
            continue
        box = (min(m[1][0] for m in members), min(m[1][1] for m in members),
               max(m[1][2] for m in members), max(m[1][3] for m in members))
        if any(box[0] >= f[0] - FRAME_SLACK and box[1] >= f[1] - FRAME_SLACK
               and box[2] <= f[2] + FRAME_SLACK and box[3] <= f[3] + FRAME_SLACK for f in frames):
            continue
        refs = sorted(m[0] for m in discrete)
        shown = ', '.join(refs[:8]) + (' ...' if len(refs) > 8 else '')
        findings.append(('DISCRETE_GROUP', name,
                         '%d discrete parts (%s) form a circuit but no functional frame groups them; add a frame or move the group to its own sheet'
                         % (len(discrete), shown),
                         {'rule': 'DISCRETE_GROUP.UNGROUPED', 'refs': refs,
                          'bbox_mm': [round(v, 3) for v in box]}))


def check_text_pairs(texts, name, findings):
    items = sorted(texts, key=lambda t: t['box'][0])
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            if b['box'][0] >= a['box'][2]:
                break
            ov = _overlap(a['box'], b['box'])
            w, h = _positive(ov)
            if w > TEXT_MIN and h > TEXT_MIN:
                findings.append(('TEXT_PAIR', name, '"%s" overlaps "%s"' % (a['text'].strip(), b['text'].strip()),
                                 {'overlap_mm': [round(v, 3) for v in ov], 'a': a['text'], 'b': b['text']}))


def check_wire_text(segments, texts, name, findings):
    for t in texts:
        if not t['text'].strip():
            continue
        box = (t['box'][0] + TEXT_MIN, t['box'][1] + TEXT_MIN, t['box'][2] - TEXT_MIN, t['box'][3] - TEXT_MIN)
        if box[0] >= box[2] or box[1] >= box[3]:
            continue
        best = max((inside_length(a, b, box) for a, b in segments), default=0.0)
        if best > WIRE_TEXT_MIN:
            findings.append(('WIRE_TEXT', name, 'Wire runs through text "%s"' % t['text'].strip(),
                             {'inside_mm': round(best, 3), 'box': [round(v, 3) for v in t['box']]}))


def _layout_components(blob, where):
    items = blob.get('components') if isinstance(blob, dict) else blob
    if not isinstance(items, list):
        raise ValueError('Konnect layout JSON without components list: ' + where)
    result = []
    for c in items:
        if not isinstance(c, dict) or 'reference' not in c:
            raise ValueError('Konnect layout component without reference: ' + where)
        if isinstance(c.get('bounds'), dict):
            b = c['bounds']
            box = (float(b['x_min']), float(b['y_min']), float(b['x_max']), float(b['y_max']))
        else:
            raw = c.get('bbox_mm') or c.get('bounds')
            box = tuple(float(v) for v in raw)
        result.append((str(c['reference']), box, str(c.get('lib_id', ''))))
    return result


def layout_coverage(sheet_names, layout_names):
    """Report which sheets lack geometry needed to screen symbol bodies."""
    expected, provided = set(sheet_names), set(layout_names)
    missing = sorted(expected - provided)
    unexpected = sorted(provided - expected)
    return {'required': True, 'complete': not missing,
            'provided_sheets': sorted(expected & provided),
            'missing_sheets': missing, 'unexpected_sheets': unexpected}


def _layout_status(findings, coverage):
    if findings:
        return 'OVERLAPS_FOUND'
    if not coverage['complete'] or coverage['unexpected_sheets']:
        return 'INCOMPLETE'
    return 'NO_OVERLAP_DETECTED'


def _is_power_symbol(reference, lib_id):
    return (str(lib_id).lower().startswith('power:')
            or str(reference).upper().startswith(('#PWR', '#FLG')))


def check_symbols(components, segments, name, findings):
    order = sorted(components, key=lambda c: c[1][0])
    for i, (ra, a, la) in enumerate(order):
        for rb, b, lb in order[i + 1:]:
            if b[0] >= a[2]:
                break
            ov = _overlap(a, b)
            w, h = _positive(ov)
            if w > PAIR_MIN and h > PAIR_MIN:
                power_overlap = _is_power_symbol(ra, la) or _is_power_symbol(rb, lb)
                rule = 'POWER_SYMBOL.OVERLAP' if power_overlap else 'SYMBOL.OVERLAP'
                if power_overlap:
                    message = '%s (%s) overlaps %s (%s)' % (ra, la, rb, lb)
                else:
                    message = '%s overlaps %s' % (ra, rb)
                findings.append(('SYMBOL_PAIR', name, message,
                                 {'rule': rule, 'a': ra, 'a_lib_id': la, 'b': rb, 'b_lib_id': lb,
                                  'overlap_mm': [round(v, 3) for v in ov]}))
    for ref, box, lib in components:
        inner = (box[0] + TEXT_MIN, box[1] + TEXT_MIN, box[2] - TEXT_MIN, box[3] - TEXT_MIN)
        if inner[0] >= inner[2] or inner[1] >= inner[3]:
            continue
        best = max((inside_length(p, q, inner) for p, q in segments), default=0.0)
        if best > WIRE_SYMBOL_MIN:
            findings.append(('SYMBOL_PAIR', name, 'Wire crosses %s (%s)' % (ref, lib), {'inside_mm': round(best, 3)}))


def check_labels(page_labels, segments, texts, name, findings, min_entry):
    merged = runs(segments)
    # One global/hierarchical label per net per page: KiCad merges repeated
    # names into one net without an ERC warning, so every extra instance is
    # flagged and the sheet keeps exactly one interface per net.
    groups = {}
    for lab in page_labels:
        if lab['kind'] in ('global_label', 'hierarchical_label'):
            groups.setdefault(lab['text'], []).append(lab)
    for text, labs in sorted(groups.items()):
        if len(labs) > 1:
            at = ', '.join('(%g,%g)' % (l['x'], l['y']) for l in labs)
            findings.append(('LABEL', name, 'Net "%s" carries %d hierarchical/global labels on this sheet at %s; keep one label per net per page'
                             % (text, len(labs), at),
                             {'rule': 'LABEL.DUPLICATE_NET', 'uuid': labs[0]['uuid'], 'count': len(labs)}))
    for lab in page_labels:
        where = '%s "%s" @(%g,%g)' % (lab['kind'], lab['text'], lab['x'], lab['y'])
        hit = run_at(lab['x'], lab['y'], merged)
        if hit is None:
            findings.append(('LABEL', name, where + ' is not on a wire (directly on a pin or floating)',
                             {'rule': 'LABEL.OFF_WIRE', 'uuid': lab['uuid']}))
            continue
        lo, hi, axis = hit
        # Exact text length from the SVG record when present, else a font estimate.
        record = next((t for t in texts if t['text'] == lab['text'] and math.hypot(t['x'] - lab['x'], t['y'] - lab['y']) < 3.0), None)
        length = record['length'] if record else len(lab['text']) * lab['height'] * CHAR_FACTOR
        if lab['kind'] == 'label':
            # Net labels: the wire must continue past the anchor on both sides.
            if min(abs(lab['x'] - lo) if axis == 0 else abs(lab['y'] - lo), abs(lab['x'] - hi) if axis == 0 else abs(lab['y'] - hi)) <= 1e-3:
                findings.append(('LABEL', name, where + ' sits at a wire end; move it into the wire',
                                 {'rule': 'LABEL.WIRE_END', 'uuid': lab['uuid']}))
            angle = int(round(lab['angle'])) % 360
            # Measured on kicad-cli SVG: the baseline runs right for 0/180 and
            # upward (toward smaller y) for 90/270; justify right makes the text
            # end at the anchor, so it extends the opposite way.
            if angle in (90, 270):
                axis, sign = 1, -1
            else:
                axis, sign = 0, 1
            if lab['justify_right']:
                sign = -sign
            pos = lab['x'] if axis == 0 else lab['y']
            ahead = (hi - pos) if sign == 1 else (pos - lo)
            if ahead + 1e-6 < length + 0.25:
                findings.append(('LABEL', name, where + ': text ends past the wire end (text %.2f mm, wire ahead %.2f mm)' % (length, ahead),
                                 {'rule': 'LABEL.TEXT_PAST_WIRE', 'uuid': lab['uuid']}))
        else:
            # Global/hierarchical labels connect at the anchor, so a wire may end
            # there; the body extends along the text direction, and the entry wire
            # must come from the opposite side with visible length.
            entry = {'0': (lab['x'] - lo, 0), '180': (hi - lab['x'], 0), '90': (hi - lab['y'], 1), '270': (lab['y'] - lo, 1)}
            key = str(int(round(lab['angle'])) % 360)
            if key in entry and axis == entry[key][1] and entry[key][0] + 1e-6 < min_entry:
                findings.append(('LABEL', name, where + ': entry wire shorter than %.2f mm before the label' % min_entry,
                                 {'rule': 'LABEL.ENTRY_SHORT', 'uuid': lab['uuid']}))


def write_png(path, bitmap):
    """Write a pypdfium2 bitmap as PNG without Pillow (stdlib zlib only)."""
    width, height = bitmap.width, bitmap.height
    channels, stride = bitmap.n_channels, bitmap.stride
    raw = bytes(bitmap.buffer)
    rows = bytearray()
    for y in range(height):
        row = raw[y * stride:y * stride + width * channels]
        if channels >= 3 and 'BGR' in str(bitmap.format):      # PDFium natives are BGR/BGRx
            row = bytearray(row)
            row[0::channels], row[2::channels] = row[2::channels], row[0::channels]
        if channels == 4:
            row = bytes(row[0::channels]) + bytes(row[1::channels]) + bytes(row[2::channels])   # drop alpha
            channels_row = 3
        else:
            channels_row = channels
        rows += b'\x00' + bytes(row)
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    color = {1: 0, 3: 2}.get(channels_row)
    if color is None:
        raise ValueError('Unsupported PDFium bitmap format %s' % bitmap.format)
    (path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, color, 0, 0, 0))
                       + chunk(b'IDAT', zlib.compress(bytes(rows), 6)) + chunk(b'IEND', b''))


def render_png(pdf, out_dir, dpi):
    """Rasterize every page of a schematic PDF to PNG with pypdfium2."""
    try:
        import pypdfium2
    except ImportError as exc:
        raise RuntimeError('pypdfium2 is required for --png: python -m pip install pypdfium2') from exc
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    stem = pdf.stem
    document = pypdfium2.PdfDocument(str(pdf))
    try:
        for index in range(len(document)):
            page = document[index]
            bitmap = page.render(scale=dpi / 72.0)
            target = out_dir / ('%s-page%d.png' % (stem, index + 1))
            write_png(target, bitmap)
            written.append(target.name)
    finally:
        document.close()
    return written


def export_pdf(cli, top, folder):
    target = folder / (top.stem + '.pdf')
    subprocess.run([cli, 'sch', 'export', 'pdf', '-o', str(target), str(top)], check=True, capture_output=True)
    return target


def run(root, top, cli, layouts, min_entry, png_dir=None, dpi=200, group_min_parts=3, group_gap=12.7, group_enabled=True):
    root = Path(root).resolve()
    trees = sheets(root, top)
    findings, summary, inputs = [], {}, {}
    rendered = []
    frame_skipped, frame_error, svgs, frame_svgs = [], None, {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        try:
            export_svg(cli, local(root, top), tmp)
            svgs = svg_map(root, Path(top).stem, trees, tmp)
            if png_dir is not None:
                rendered = render_png(export_pdf(cli, local(root, top), tmp), png_dir, dpi)
            frames_dir = tmp / 'frames'
            frames_dir.mkdir()
            export_svg(cli, local(root, top), frames_dir, with_sheet=True)
            frame_svgs = svg_map(root, Path(top).stem, trees, frames_dir)
        except (OSError, subprocess.CalledProcessError) as exc:
            if not svgs:
                svgs = {}
                findings.append(('SVG_EXPORT', top, 'kicad-cli SVG export failed: %s' % getattr(exc, 'stderr', exc), None))
            else:
                frame_error = str(exc)
        for name, tree in trees.items():
            segments = wire_segments(tree)
            page_labels = labels(tree)
            inputs[name] = len(segments)
            check_frames(tree, name, findings)
            check_out_of_frame(tree, name, findings)
            texts = svg_texts(svgs[name]) if name in svgs else []
            if name not in svgs and svgs:
                findings.append(('SVG_MISSING', name, 'No exported SVG matched this sheet; text checks skipped', None))
            check_text_pairs(texts, name, findings)
            # Exact ink test: glyph strokes against wires, outlines and other glyphs.
            check_strokes(svg_strokes(svgs[name], wire_segments(tree, buses=True),
                                     [(l['x'], l['y']) for l in page_labels if l['kind'] != 'label']), name, findings)
            check_wire_text(segments, texts, name, findings)
            check_labels(page_labels, wire_segments(tree, buses=True), texts, name, findings, min_entry)
            if name in layouts:
                components = _layout_components(json.loads(local(root, layouts[name]).read_text(encoding='utf-8-sig')), layouts[name])
                check_symbols(components, segments, name, findings)
                if group_enabled:
                    check_discrete_groups(components, functional_frames(tree), name, findings, group_min_parts, group_gap)
            frame_checked = False
            if name in frame_svgs:
                frame_checked = check_drawing_frame(name, drawing_frame(frame_svgs[name]), texts,
                                                    svg_strokes(frame_svgs[name], wire_segments(tree, buses=True)), segments, findings)
            if not frame_checked:
                frame_skipped.append(name)
            summary[name] = {'wires': len(segments), 'labels': len(page_labels), 'svg_texts': len(texts),
                             'layout': 'checked' if name in layouts else 'not_provided',
                             'drawing_frame': 'checked' if frame_checked else 'not_detected',
                             'discrete_group': ('disabled' if not group_enabled else
                                                'checked' if name in layouts else 'skipped_no_layout')}
    counts = {}
    for section in sorted({f[0] for f in findings}):
        counts[section] = sum(1 for f in findings if f[0] == section)
    coverage = layout_coverage(trees.keys(), layouts.keys())
    status = _layout_status(findings, coverage)
    if frame_error:
        findings.append(('OVER_FRAME', top, 'With-sheet SVG export failed; drawing-frame screen skipped: %s' % frame_error, None))
    manual_remaining = []
    if coverage['missing_sheets']:
        manual_remaining.append('Symbol-body overlap and discrete-part grouping were not screened on sheets missing --layout: ' + ', '.join(coverage['missing_sheets']))
    if coverage['unexpected_sheets']:
        manual_remaining.append('Unused --layout entries do not match hierarchy sheets: ' + ', '.join(coverage['unexpected_sheets']))
    if frame_skipped:
        manual_remaining.append('Drawing-frame crossing was not screened on sheets without a detectable worksheet border: ' + ', '.join(frame_skipped))
    manual_remaining.append('Readability (crowding, confusing routing) is not judged by any script; look at the PNG of every page for that')
    return {'status': status,
            'scope': 'schematic_graphic_and_text_overlap_only', 'production_authorized': False,
            'layout_coverage': coverage, 'counts': counts, 'pages': summary,
            'findings': findings, 'png': rendered, 'png_dpi': dpi if rendered else None,
            'sections': ['SHEET_FRAME', 'OUT_OF_FRAME', 'OVER_FRAME', 'TEXT_PAIR', 'SYMBOL_PAIR', 'WIRE_TEXT', 'LABEL', 'STROKE', 'DISCRETE_GROUP'],
            'manual_remaining': manual_remaining}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('project'); p.add_argument('--schematic', required=True); p.add_argument('--kicad-cli', default='kicad-cli')
    p.add_argument('--layout', action='append', default=[], metavar='SHEET=JSON', help='Konnect get_schematic_layout result for SHEET (root-relative path)')
    p.add_argument('--min-entry', type=float, default=2.54, help='Required wire length entering a global/hierarchical label (mm)')
    p.add_argument('--output-dir', help='New directory for overlap-report.json (required for --png)')
    p.add_argument('--png', action='store_true', help='Also export a PDF with kicad-cli and rasterize every page to PNG in --output-dir (needs pypdfium2) for visual review')
    p.add_argument('--dpi', type=int, default=200, help='PNG resolution for --png (default 200)')
    p.add_argument('--group-min-parts', type=int, default=3, help='Minimum discrete parts in one cluster before DISCRETE_GROUP reports (default 3)')
    p.add_argument('--group-gap', type=float, default=12.7, help='Chain distance (mm) joining nearby discrete parts into one group (default 12.7)')
    p.add_argument('--no-group', action='store_true', help='Skip the DISCRETE_GROUP functional-frame check entirely')
    a = p.parse_args()
    try:
        layouts = {}
        for item in a.layout:
            sheet, _, path = item.partition('=')
            if not sheet or not path:
                raise ValueError('--layout expects SHEET=JSON')
            layouts[sheet.replace('\\', '/')] = path
        if a.png and not a.output_dir:
            raise ValueError('--png requires --output-dir')
        out = None
        if a.output_dir:
            out = Path(a.output_dir)
            if out.exists():
                raise ValueError('New report directory required')
            out.mkdir(parents=True)
        r = run(a.project, a.schematic, a.kicad_cli, layouts, a.min_entry, out if a.png else None, a.dpi, a.group_min_parts, a.group_gap, not a.no_group)
        if out:
            (out / 'overlap-report.json').write_text(json.dumps(r, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if r['status'] == 'NO_OVERLAP_DETECTED' else 2
    except Exception as e:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(e), 'production_authorized': False, 'findings': [blocking('INPUT.CONTRACT', e)]}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    import sys
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    raise SystemExit(main())
