"""Descriptive student score bands over immutable consolidated-CO evidence.

These ranges classify individual percentages, not programme cohort levels.
No live answers, marks recalculation, target mutation or guessed student levels.
"""
import html
import io
import math

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

BANDS = (
    {'id': 'under40', 'label': '0–<40%', 'min': 0, 'max': 40},
    {'id': '40to60', 'label': '40–<60%', 'min': 40, 'max': 60},
    {'id': '60to70', 'label': '60–<70%', 'min': 60, 'max': 70},
    {'id': '70plus', 'label': '70–100%', 'min': 70, 'max': 100},
    {'id': 'not_assessed', 'label': 'Not assessed', 'min': None, 'max': None},
)
METHOD = ('Student CO percentages are read from the selected saved consolidated-CO snapshot. '
    'Score bands are descriptive percentage ranges, not institutional attainment levels or pass/fail grades. '
    'Each row counts students with saved eligible assessment evidence for this course offering, '
    'not the full enrolled roster. Missing or incomplete results stay not assessed, never zero. '
    'The last range includes 100%; other upper boundaries are exclusive. '
    'Programme cohort levels and the saved student comparison percentage are separate measures. '
    'Absent/malpractice/deleted answers remain excluded by the original report calculation.')


def percent(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0 <= value <= 100 else None


def value_for(course, student, code, component):
    cell = (student.get('cos') or {}).get(code) or {}
    if course.get('issues') or cell.get('status') != 'ready':
        return None
    return percent(cell.get('percent' if component == 'combined' else component))


def band_for(value):
    if value is None:
        return 'not_assessed'
    return next(b['id'] for b in BANDS[:-1] if b['min'] <= value and (value < b['max'] or b['max'] == 100 and value == 100))


def view(course, search='', page=1, page_size=10, co=None, band='all', component='combined', export=False):
    codes = [c['code'] for c in course['cos']]
    if component not in ('combined', 'internal', 'external') or band not in {'all', *(b['id'] for b in BANDS)}:
        raise HTTPException(400, 'Invalid student distribution selection')
    if co and co not in codes:
        raise HTTPException(404, 'CO not found in this course snapshot')
    if band != 'all' and not co:
        raise HTTPException(400, 'Select a CO before selecting a score band')
    if isinstance(page, bool) or isinstance(page_size, bool) or page < 1 or not 1 <= page_size <= 50:
        raise HTTPException(400, 'Invalid student page')
    source = course.get('_students') or []
    comparison = percent(course.get('comparison_percent'))
    distribution = []
    for code in codes:
        counts = {b['id']: 0 for b in BANDS}
        values = []
        for student in source:
            value = value_for(course, student, code, component)
            counts[band_for(value)] += 1
            if value is not None:
                values.append(value)
        distribution.append({'code': code, 'total': len(source), 'assessed': len(values),
            'not_assessed': counts['not_assessed'], 'counts': counts,
            'meeting_comparison': sum(v >= comparison for v in values) if comparison is not None else None})
    needle = search.strip().casefold()
    matches = [s for s in source if (not needle or needle in ' '.join(str(s.get(k) or '') for k in ('name', 'roll_no', 'enrollment_no')).casefold())
        and (band == 'all' or band_for(value_for(course, s, co, component)) == band)]
    matches.sort(key=lambda s: (str(s.get('roll_no') or s.get('enrollment_no') or '').casefold(), str(s.get('name') or '').casefold(), str(s.get('key') or '')))
    pages = max(1, (len(matches) + page_size - 1) // page_size)
    page = min(page, pages)
    selected = matches if export else matches[(page - 1) * page_size:page * page_size]
    # A separate display field avoids changing frozen percentages or the original heatmap contract.
    items = [{**s, 'distribution_values': {code: {'percent': value_for(course, s, code, component),
        'band': band_for(value_for(course, s, code, component))} for code in codes}} for s in selected]
    return {'course': {k: v for k, v in course.items() if k != '_students'},
        'selection': {'co': co, 'band': band, 'component': component, 'search': search},
        'distribution': {'bands': list(BANDS), 'rows': distribution, 'total': len(source),
            'unmatched': sum(not s.get('matched') for s in source), 'comparison_percent': comparison, 'method': METHOD},
        'students': {'items': items, 'total': len(matches), 'page': page, 'pages': pages}}


def workbook(data, report_id):
    book = Workbook(); sheet = book.active; sheet.title = 'Student CO scores'
    codes = [data['selection']['co']] if data['selection']['co'] else [r['code'] for r in data['distribution']['rows']]
    sheet.append(['Student', 'Roll number', 'Enrollment number', 'Roster matched'] + [f'{c} %' for c in codes] + [f'{c} score band' for c in codes])
    labels = {b['id']: b['label'] for b in BANDS}
    for row in data['students']['items']:
        sheet.append([row.get('name'), row.get('roll_no'), row.get('enrollment_no'), bool(row.get('matched'))] +
            [row['distribution_values'][c]['percent'] for c in codes] + [labels[row['distribution_values'][c]['band']] for c in codes])
    summary = book.create_sheet('Course score distribution')
    summary.append(['CO', 'Students with evidence', 'Assessed'] + [b['label'] for b in BANDS] + ['Meeting comparison'])
    for row in data['distribution']['rows']:
        summary.append([row['code'], row['total'], row['assessed']] + [row['counts'][b['id']] for b in BANDS] + [row['meeting_comparison']])
    info = book.create_sheet('Report info')
    for key, value in [('Snapshot', report_id), ('Course', data['course']['name']), ('Batch', data['course'].get('batch')),
            ('Component', data['selection']['component']), ('Selected CO', data['selection']['co'] or 'All COs'),
            ('Selected band', next((b['label'] for b in BANDS if b['id']==data['selection']['band']), 'All bands')),
            ('Student search', data['selection']['search']), ('Matching students', data['students']['total']),
            ('Comparison %', data['distribution']['comparison_percent']), ('Method', METHOD),
            ('Privacy', 'Contains student identifiers. Export access is recorded.')]:
        info.append([key, value])
    for sheet in book:
        sheet.freeze_panes = 'A2'; sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]: cell.font = Font(bold=True)
        for column in sheet.columns: sheet.column_dimensions[column[0].column_letter].width = 24
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str): cell.data_type = 's'
                cell.alignment = Alignment(wrap_text=True, vertical='top')
    stream = io.BytesIO(); book.save(stream); return stream.getvalue()


def pdf_html(data, report_id):
    e = lambda value: html.escape(str(value if value is not None and value != '' else '—'))
    codes = [data['selection']['co']] if data['selection']['co'] else [r['code'] for r in data['distribution']['rows']]
    # Repeated narrow tables remain readable even for a course with many COs.
    body = ''
    for start in range(0, max(1, len(codes)), 6):
        subset = codes[start:start + 6]
        body += '<table><thead><tr>' + ''.join(f'<th>{e(h)}</th>' for h in ['Student / roll / enrollment'] + [f'{c} %' for c in subset]) + '</tr></thead><tbody>'
        for row in data['students']['items']:
            name = f'{row.get("name") or "Name not recorded"} / {row.get("roll_no") or "—"} / {row.get("enrollment_no") or "—"}'
            if not row.get('matched'): name += ' (roster unmatched)'
            body += '<tr><td>' + e(name) + '</td>' + ''.join(f'<td>{e(row["distribution_values"][c]["percent"])}</td>' for c in subset) + '</tr>'
        body += '</tbody></table>'
    summary = '<table><thead><tr><th>CO</th>' + ''.join(f'<th>{e(b["label"])}</th>' for b in BANDS) + '</tr></thead><tbody>'
    for row in data['distribution']['rows']:
        summary += '<tr><td>' + e(row['code']) + '</td>' + ''.join(f'<td>{row["counts"][b["id"]]}</td>' for b in BANDS) + '</tr>'
    summary += '</tbody></table>'
    selected=data['selection']
    band_label=next((b['label'] for b in BANDS if b['id']==selected['band']), 'All bands')
    selection=f"{selected['component'].title()} · {selected['co'] or 'All COs'} · {band_label} · Search: {selected['search'] or 'All students'}"
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}body{font:11px Arial;color:#253e50}h1{font-size:22px}p{line-height:1.5}table{width:100%;border-collapse:collapse;margin:15px 0}td,th{padding:7px;border:1px solid #d8e2ea;text-align:left;overflow-wrap:anywhere}th{background:#eff4f7}thead{display:table-header-group}tr{break-inside:avoid}</style></head><body>'
        '<h1>Student CO score distribution</h1>' + f'<p>{e(data["course"]["name"])} · {e(data["course"].get("batch"))} · Snapshot {e(report_id)}</p>'
        f'<p>{e(selection)} · {data["students"]["total"]} matching students. Contains student identifiers; export access is recorded.</p>'
        f'<p>{e(METHOD)}</p><h2>Whole-course distribution</h2>' + summary + '<h2>Matching students</h2>' + (body if data['students']['total'] else '<p>No matching students.</p>') + '</body></html>')
