"""Descriptive course/PO mapping means; never recalculates attainment or fills gaps."""
import asyncio
import html
import io
import math
from collections import Counter
from numbers import Real

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app.services import report_co_register as catalogue
from app.services.report_po_register import definitions, normal_code

NOTE = ('Each cell is the arithmetic mean of explicitly recorded, valid CO-PO weights for the course (0-3). '
        'Explicit zero means no correlation; blank means no usable recorded value. Missing pairs are excluded from the mean '
        'and reported as incomplete coverage, never filled with zero. This descriptive summary is not attainment or an '
        'institution-approved consolidation rule. Programmes have separate PO columns; PSOs are excluded.')
ISSUES = {'co_definitions': 'Missing, duplicate or incomplete CO definitions', 'po_definitions': 'Missing or incomplete programme PO definitions',
          'invalid_matrix': 'Invalid matrix structure', 'unlisted_co': 'Matrix references an unlisted CO',
          'unlisted_po': 'Matrix references an unlisted PO', 'invalid_weight': 'Invalid mapping weight (expected 0-3)',
          'duplicate_code': 'Duplicate matrix code', 'missing_pairs': 'Some CO-PO pairs are not recorded', 'missing_matrix': 'No matrix saved'}
PSO_NOTE = NOTE.replace('Programmes have separate PO columns; PSOs are excluded.', 'Programmes have separate PSO columns; POs are shown in the PO view.')


def valid_weight(value):
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value) and 0 <= value <= 3


def course_matrix(course, raw, columns, po_state, *, family='PO'):
    has_matrix = bool(raw)
    issues = set()
    if course['status'] != 'documented':
        issues.add('co_definitions')
    if po_state != 'documented':
        issues.add('po_definitions')
    matrix = raw if isinstance(raw, dict) else {}
    if has_matrix and not isinstance(raw, dict):
        issues.add('invalid_matrix')
    if not has_matrix:
        issues.add('missing_matrix')
    codes = [normal_code(co['code']) for co in course['outcomes'] if co['code']]
    counts = Counter(codes)
    known = set(codes)
    normalized = {}
    declared = {c['code'] for c in columns if c['declared']}
    observed = set()
    for co, mapping in matrix.items():
        code = normal_code(str(co))
        if code not in known:
            issues.add('unlisted_co')
        if code in normalized:
            issues.add('duplicate_code')
            normalized[code] = None  # Ambiguous rows are not averaged.
            continue
        if not isinstance(mapping, dict):
            issues.add('invalid_matrix')
            normalized[code] = None
            continue
        row, duplicated = {}, set()
        for po, value in mapping.items():
            po = normal_code(str(po))
            if family == 'PO' and po.startswith('PSO') or family == 'PSO' and not po.startswith('PSO'):
                continue
            observed.add(po)
            if po not in declared:
                issues.add('unlisted_po')
            if po in row:
                duplicated.add(po)
                issues.add('duplicate_code')
            row[po] = value if valid_weight(value) else None
            if row[po] is None:
                issues.add('invalid_weight')
        for po in duplicated:
            row[po] = None
        normalized[code] = row
    source = []
    for co in course['outcomes']:
        code = normal_code(co['code'])
        row = normalized.get(code) if counts[code] == 1 else None
        source.append({'code': co['code'], 'statement': co['statement'],
                       'weights': {c['code']: row.get(c['code']) if row else None for c in columns}})
    cells = {}
    for column in columns:
        po = column['code']
        values = [co['weights'][po] for co in source if co['weights'][po] is not None]
        cells[po] = {'mean': round(sum(values) / len(values), 2) if values else None,
                     'recorded': len(values), 'expected': len(source)}
        if (column['declared'] or po in observed) and (len(values) != len(source) or not source):
            issues.add('missing_pairs')
    status = 'missing' if not has_matrix else 'partial' if issues else 'recorded'
    return {**{k: course[k] for k in ('id', 'name', 'code', 'programme', 'programme_id', 'department', 'batch', 'semester')},
            'status': status, 'has_matrix': has_matrix, 'issues': sorted(issues), 'cells': cells, 'co_rows': source}


async def build(db, institute_id, programme=None, department=None, batch=None, semester=None,
                search='', status='all', page=1, page_size=25, export=False, course=None, family='PO'):
    if family not in ('PO', 'PSO'):
        raise HTTPException(400, 'Choose PO or PSO')
    if status not in ('all', 'with_matrix', 'recorded', 'partial', 'missing'):
        raise HTTPException(400, 'Invalid mapping status')
    if page < 1 or not 1 <= page_size <= 100:
        raise HTTPException(400, 'Invalid pagination')
    selected_course = course
    if selected_course:
        catalogue.oid(selected_course, "course")
    base = await catalogue.build(db, institute_id, programme, department, batch, semester, export=True)
    courses = base['courses']['items']
    ids = [ObjectId(c['id']) for c in courses]
    pids = [ObjectId(c['programme_id']) for c in courses if c['programme_id'] and ObjectId.is_valid(c['programme_id'])]
    matrices, programmes = await asyncio.gather(
        db['subjectDetails'].find({'institute_id': institute_id, '_id': {'$in': ids}}, {'co_po_matrix': 1}).to_list(None),
        db['programmeDetails'].find({'institute_id': institute_id, '_id': {'$in': pids}}, {'po': 1, 'pso': 1}).to_list(None))
    matrices = {str(m['_id']): m.get('co_po_matrix') for m in matrices}
    programmes = {str(p['_id']): p for p in programmes}
    groups = {}
    for course in courses:
        pid = course['programme_id'] or 'unassigned'
        if pid not in groups:
            outcomes, states = definitions(programmes.get(pid, {}))
            columns = {normal_code(p['code']): {'code': normal_code(p['code']), 'statement': p['statement'], 'declared': True}
                       for p in outcomes[family] if p['code']}
            groups[pid] = {'id': pid, 'name': course['programme'], 'columns': columns, 'po_state': states[family]}
        matrix = matrices.get(course['id'])
        if isinstance(matrix, dict):
            for mapping in matrix.values():
                if isinstance(mapping, dict):
                    for key in mapping:
                        code = normal_code(str(key))
                        if code.startswith('PSO') == (family == 'PSO'):
                            groups[pid]['columns'].setdefault(code, {'code': code, 'statement': '', 'declared': False})
    for group in groups.values():
        group['columns'] = sorted(group['columns'].values(), key=lambda c: (len(c['code']), c['code']))
    rows = [course_matrix(c, matrices.get(c['id']), groups[c['programme_id'] or 'unassigned']['columns'],
                          groups[c['programme_id'] or 'unassigned']['po_state'], family=family) for c in courses]
    coverage = []
    for group in groups.values():
        members = [r for r in rows if (r['programme_id'] or 'unassigned') == group['id']]
        coverage.append({'id': group['id'], 'name': group['name'], **{s: sum(r['status'] == s for r in members)
                                                                                for s in ('recorded', 'partial', 'missing')}})
    needle = search.strip().casefold()
    matched = [r for r in rows if (not selected_course or r['id'] == selected_course) and (status == 'all' or r['status'] == status or status == 'with_matrix' and r['has_matrix']) and
               (not needle or needle in ' '.join([r['name'], r['code'], r['programme'], r['department']]).casefold())]
    total = len(matched)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    return {**{key: base[key] for key in ('institute', 'generated_at', 'scope', 'scope_labels', 'filters')},
        'selection': {'search': search.strip(), 'status': status, 'course':selected_course, 'family': family}, 'note': NOTE if family == 'PO' else PSO_NOTE,
        'summary': {'total': len(rows), 'with_matrix': sum(r['has_matrix'] for r in rows),
                    'missing': sum(r['status'] == 'missing' for r in rows), 'partial': sum(r['status'] == 'partial' for r in rows)},
        'groups': [{k: v for k, v in g.items() if k != 'po_state'} for g in groups.values()], 'coverage': coverage,
        'courses': {'items': matched if export else matched[(page - 1) * page_size:page * page_size],
                    'total': total, 'page': page, 'pages': pages}}


def workbook(report):
    book = Workbook()
    info = book.active
    info.title = 'Report info'
    for key, value in [('Institute', report['institute']), ('Generated UTC', report['generated_at']),
                        *report['scope_labels'].items(), *report['selection'].items(), ('Method', NOTE)]:
        info.append([key, value])
    info.column_dimensions['B'].width = 100
    for n, group in enumerate(report['groups'], 1):
        courses = [r for r in report['courses']['items'] if (r['programme_id'] or 'unassigned') == group['id']]
        if not courses:
            continue
        codes = [c['code'] for c in group['columns']]
        matrix = book.create_sheet(f'Matrix {n}')
        matrix.append([group['name'] or 'Unassigned programme'])
        matrix.append(['Course', 'Course code', 'Department', 'Batch', 'Semester', 'Status', *codes, 'Issues'])
        detail = book.create_sheet(f'CO detail {n}')
        detail.append([group['name'] or 'Unassigned programme'])
        detail.append(['Course', 'Course code', 'CO code', 'CO statement', *codes])
        for row in courses:
            matrix.append([row['name'], row['code'], row['department'], row['batch'], row['semester'], row['status'],
                           *[row['cells'][c]['mean'] for c in codes], '; '.join(ISSUES[i] for i in row['issues'])])
            for co in row['co_rows']:
                detail.append([row['name'], row['code'], co['code'], co['statement'], *[co['weights'][c] for c in codes]])
        for sheet in (matrix, detail):
            sheet.freeze_panes = 'C3'
            sheet.auto_filter.ref = f'A2:{sheet.cell(sheet.max_row, sheet.max_column).coordinate}'
            for cell in sheet[2]:
                cell.font = Font(bold=True)
            for column in sheet.columns:
                sheet.column_dimensions[column[0].column_letter].width = 25
    for sheet in book:
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
                cell.alignment = Alignment(wrap_text=True, vertical='top')
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def pdf_html(report):
    e = lambda v: html.escape(str(v if v is not None and v != '' else '-'))
    sections = []
    for group in report['groups']:
        courses = [r for r in report['courses']['items'] if (r['programme_id'] or 'unassigned') == group['id']]
        if not courses:
            continue
        codes = [c['code'] for c in group['columns']]
        header = ''.join(f'<th>{e(c)}</th>' for c in ['Course', 'Code', 'Batch / semester', 'Status', *codes])
        rows = ''
        for row in courses:
            cells = [row['name'], row['code'], f"{row['batch']} / {row['semester']}", row['status']]
            cells += [f"{row['cells'][c]['mean']} ({row['cells'][c]['recorded']}/{row['cells'][c]['expected']})"
                      if row['cells'][c]['mean'] is not None else None for c in codes]
            rows += '<tr>' + ''.join(f'<td>{e(v)}</td>' for v in cells) + '</tr>'
        sections.append(f'<h2>{e(group["name"])}</h2><table><thead><tr>{header}</tr></thead><tbody>{rows}</tbody></table>')
    scope = ' · '.join(f'{k.title()}: {v}' for k, v in {**report['scope_labels'], **report['selection']}.items())
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}'
            'body{font:11px Arial;color:#20364a}table{width:100%;border-collapse:collapse;margin-bottom:22px}'
            'thead{display:table-header-group}td,th{border:1px solid #d9e0e7;padding:6px;text-align:left;overflow-wrap:anywhere}'
            'th{background:#f1f5f9}h2{font-size:15px}</style></head><body><h1>Course–PO Mapping Matrix</h1>'
            f'<p>{e(report["institute"])} · {e(report["generated_at"][:16].replace("T", " "))} UTC</p>'
            f'<p>{e(scope)}</p><p>{e(NOTE)}</p><p>Cell: mean (recorded CO values / registered CO entries).</p>'
            + (''.join(sections) or '<p>No matching courses.</p>') + '</body></html>')
