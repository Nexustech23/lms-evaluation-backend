"""Programme definitions only: PO/PSO identities remain separate from attainment."""
import asyncio
import html
import io
import re
from collections import Counter
from datetime import datetime, timezone

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app.models.institute import institute_type_of
from app.services.report_co_register import label, oid
from app.services.reports_overview import institute_name_of

NOTE = ('This register shows current programme definitions, not attainment. PO and PSO are separate outcome types. '
        'Documented means codes and statements are present, correctly typed and unique within the programme. '
        'It does not certify academic quality or approval. Department filters select linked programmes; '
        'the definitions remain programme-wide. Historical versions and department-specific PSO definitions are not inferred.')
ISSUES = {'missing_code': 'Outcome code missing', 'missing_statement': 'Outcome statement missing',
          'invalid_code': 'Code does not match the outcome type', 'duplicate_code': 'Duplicate outcome code',
          'missing_outcomes': 'No definitions saved'}


def normal_code(code):
    return re.sub(r'[\s_-]', '', code).upper()


def definitions(programme):
    families = {'PO': [], 'PSO': []}
    for field, default in [('po', 'PO'), ('pso', 'PSO')]:
        raw = programme.get(field)
        if raw is None or raw == []:
            continue
        for entry in raw if isinstance(raw, list) else [raw]:
            entry = entry if isinstance(entry, dict) else {}
            code = label(entry.get('pso_code') or entry.get('po_code'))
            # Existing generic PO lists may explicitly contain PSO-prefixed codes.
            kind = 'PSO' if field == 'po' and re.fullmatch(r'PSO\d+', normal_code(code)) else default
            issues = []
            statement = label(entry.get('description'))
            if not code:
                issues.append('missing_code')
            elif not re.fullmatch(kind + r'\d+', normal_code(code)):
                issues.append('invalid_code')
            if not statement:
                issues.append('missing_statement')
            families[kind].append({'code': code, 'statement': statement, 'issues': issues})
    for rows in families.values():
        counts = Counter(normal_code(r['code']) for r in rows if r['code'])
        for row in rows:
            if row['code'] and counts[normal_code(row['code'])] > 1:
                row['issues'].append('duplicate_code')
    states = {kind: 'missing' if not rows else 'incomplete' if any(r['issues'] for r in rows) else 'documented'
              for kind, rows in families.items()}
    return families, states


def selected_status(row, kind):
    states = list(row['states'].values()) if kind == 'all' else [row['states'][kind]]
    if all(s == 'missing' for s in states):
        return 'missing'
    return 'documented' if all(s == 'documented' for s in states) else 'incomplete'


async def build(db, institute_id, programme=None, department=None, kind='all', search='', status='all',
                page=1, page_size=25, export=False):
    if kind not in ('all', 'PO', 'PSO') or status not in ('all', 'documented', 'incomplete', 'missing'):
        raise HTTPException(400, 'Invalid outcome type or documentation status')
    if page < 1 or not 1 <= page_size <= 100:
        raise HTTPException(400, 'Invalid pagination')
    institute = await db['instituteDetails'].find_one({'_id': institute_id})
    if not institute or institute_type_of(institute) != 'college':
        raise HTTPException(403, 'This report is available for colleges only')
    programme_id, department_id = oid(programme, 'programme'), oid(department, 'department')
    query = {'institute_id': institute_id, 'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}}
    programmes, departments = await asyncio.gather(
        db['programmeDetails'].find(query, {'programme_name': 1, 'programme_code': 1, 'po': 1, 'pso': 1}).to_list(None),
        db['departmentDetails'].find(query, {'department_name': 1, 'programme_id': 1}).to_list(None))
    pmap, dmap = {p['_id']: p for p in programmes}, {d['_id']: d for d in departments}
    if programme_id and programme_id not in pmap:
        raise HTTPException(404, 'Programme not found')
    if department_id and department_id not in dmap:
        raise HTTPException(404, 'Department not found')
    linked = dmap.get(department_id, {}).get('programme_id')
    if department_id and programme_id and linked != programme_id:
        raise HTTPException(400, 'Department does not belong to this programme')
    rows = []
    for p in programmes:
        if programme_id and p['_id'] != programme_id or department_id and p['_id'] != linked:
            continue
        outcomes, states = definitions(p)
        rows.append({'id': str(p['_id']), 'name': label(p.get('programme_name')), 'code': label(p.get('programme_code')),
                     'outcomes': outcomes, 'states': states})
    rows.sort(key=lambda r: (r['name'].casefold(), r['code'].casefold(), r['id']))
    summary = {'total': len(rows), 'po_entries': sum(len(r['outcomes']['PO']) for r in rows),
               'pso_entries': sum(len(r['outcomes']['PSO']) for r in rows),
               'needs_review': sum(any(s != 'documented' for s in r['states'].values()) for r in rows)}
    coverage = [{'id': r['id'], 'name': r['name'], 'po': len(r['outcomes']['PO']), 'pso': len(r['outcomes']['PSO']),
                 'po_status': r['states']['PO'], 'pso_status': r['states']['PSO']} for r in rows]
    kinds = ('PO', 'PSO') if kind == 'all' else (kind,)
    needle = search.strip().casefold()
    matches = [r for r in rows if (status == 'all' or selected_status(r, kind) == status) and
               (not needle or needle in ' '.join([r['name'], r['code'],
                 *[f"{entry['code']} {entry['statement']}" for k in kinds for entry in r['outcomes'][k]]]).casefold())]
    total = len(matches)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    if export and sum(max(1, len(r['outcomes'][k])) for r in matches for k in kinds) > 20000:
        raise HTTPException(400, 'Too many definitions to export; choose a smaller programme scope')
    return {'institute': institute_name_of(institute), 'generated_at': datetime.now(timezone.utc).isoformat(),
        'scope': {'programme': str(programme_id) if programme_id else None, 'department': str(department_id) if department_id else None},
        'scope_labels': {'programme': pmap.get(programme_id, {}).get('programme_name') or 'All',
                         'department': dmap.get(department_id, {}).get('department_name') or 'All'},
        'selection': {'kind': kind, 'search': search.strip(), 'status': status}, 'summary': summary, 'coverage': coverage,
        'filters': {'programmes': [{'id': str(p['_id']), 'name': label(p.get('programme_name'))} for p in programmes],
                    'departments': [{'id': str(d['_id']), 'name': label(d.get('department_name')),
                        'programme_id': str(d['programme_id']) if d.get('programme_id') else None} for d in departments]},
        'programmes': {'items': matches if export else matches[(page - 1) * page_size:page * page_size],
                       'total': total, 'page': page, 'pages': pages}, 'note': NOTE}


HEADERS = ['Programme', 'Programme code', 'Outcome type', 'Outcome code', 'Outcome statement', 'Documentation status', 'Issues']


def export_rows(report):
    kinds = ('PO', 'PSO') if report['selection']['kind'] == 'all' else (report['selection']['kind'],)
    for row in report['programmes']['items']:
        for kind in kinds:
            for entry in row['outcomes'][kind] or [{'code': '', 'statement': '', 'issues': ['missing_outcomes']}]:
                yield [row['name'], row['code'], kind, entry['code'], entry['statement'], row['states'][kind].title(),
                       ', '.join(ISSUES[i] for i in entry['issues'])]


def workbook(report):
    book = Workbook()
    sheet = book.active
    sheet.title = 'Programme Outcome Register'
    sheet.append(HEADERS)
    for row in export_rows(report):
        sheet.append(row)
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for col in 'ABCDEFG':
        sheet.column_dimensions[col].width = 75 if col == 'E' else 25
    info = book.create_sheet('Report info')
    for key, value in [('Institute', report['institute']), ('Generated UTC', report['generated_at']),
                        *report['scope_labels'].items(), *report['selection'].items(), ('Notes', NOTE)]:
        info.append([key, value])
    for ws in book:
        for row in ws:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
                cell.alignment = Alignment(wrap_text=True, vertical='top')
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def pdf_html(report):
    e = lambda value: html.escape(str(value if value is not None and value != '' else '-'))
    rows = ''.join('<tr>' + ''.join(f'<td>{e(v)}</td>' for v in row) + '</tr>' for row in export_rows(report))
    scope = ' · '.join(f'{k.title()}: {v}' for k, v in {**report['scope_labels'], **report['selection']}.items())
    return ('<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4 landscape}'
            'body{font:11px Arial;color:#20364a}table{width:100%;border-collapse:collapse;table-layout:fixed}'
            'th,td{padding:8px;border:1px solid #d9e0e7;text-align:left;vertical-align:top;overflow-wrap:anywhere}'
            'th{background:#f1f5f9}th:nth-child(5){width:35%}thead{display:table-header-group}'
            '</style></head><body><h1>Programme Outcome Register</h1>'
            f'<p>{e(report["institute"])} · {e(report["generated_at"][:16].replace("T", " "))} UTC</p>'
            f'<p>{e(scope)}</p><p>{e(NOTE)}</p><table><thead><tr>' + ''.join(f'<th>{h}</th>' for h in HEADERS) +
            '</tr></thead><tbody>' + (rows or '<tr><td colspan="7">No matching programmes.</td></tr>') + '</tbody></table></body></html>')
