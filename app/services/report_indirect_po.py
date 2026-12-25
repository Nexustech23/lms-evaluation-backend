"""Explicit questionnaire evidence, independent of direct marks and final PO blending."""
import asyncio
import html
import io
import math
from collections import Counter
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from app.services import report_direct_po as saved, report_jobs, report_store
from app.services.report_co_register import build as catalogue
from app.services.report_po_register import definitions, normal_code
from app.services.reports_privacy import SMALL_GROUP, LOW_NUMBER

KIND = 'indirect-po'
METHOD = ('Question scores = 100 × (rating − minimum) / (maximum − minimum); reverse-scored questions use '
          '100 − score. Each question is averaged over valid responses, then each survey PO is the mapping-weighted '
          'mean of its question means. Missing answers are excluded, never zero. Duplicate submitted respondent keys '
          'are all excluded. Surveys, populations, periods and programmes are shown separately: no implicit cross-survey '
          'average or direct/indirect blend. Target verdicts require complete question evidence and configured coverage. '
          'Under 10 valid respondents: scores and counts are suppressed. 10–39: low-number flag. Histograms are hidden '
          'if any non-empty bin has fewer than 10 responses. Legacy course-exit marks require a separately configured '
          'CO-proxy adapter and are not treated as questionnaire ratings.')


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def configuration(survey, declared):
    c = survey.get('scoring')
    if not isinstance(c, dict) or type(c.get('version')) is not int or c.get('version') != 1 or c.get('normalization') != 'linear_range' or c.get('aggregation') != 'question_mean':
        return [], ['Explicit version-1 linear-range / question-mean scoring is required']
    issues = []
    minimum = c.get('minimum_responses')
    rate = c.get('minimum_response_rate')
    if not number(minimum) or int(minimum) != minimum or minimum < SMALL_GROUP:
        issues.append('Minimum responses must be an integer of at least 10')
    if not number(rate) or not 0 < rate <= 100:
        issues.append('Minimum response rate must be above 0 and at most 100')
    raw = survey.get('questions')
    if not isinstance(raw, list) or not 1 <= len(raw) <= 100:
        return [], issues + ['Between 1 and 100 configured questions are required']
    questions = []
    seen = set()
    for q in raw:
        if not isinstance(q, dict):
            issues.append('Malformed question'); continue
        key = q.get('id'); low = q.get('minimum'); high = q.get('maximum'); step = q.get('step')
        weights = q.get('po_weights')
        valid = isinstance(key, str) and bool(key.strip()) and len(key) <= 100 and key not in seen
        valid = valid and isinstance(q.get('text'), str) and bool(q['text'].strip()) and len(q['text']) <= 2000
        valid = valid and all(number(v) for v in (low, high, step)) and high > low and step > 0
        if valid:
            span = (high-low)/step
            valid = span <= 20 and abs(span-round(span)) < 1e-8 and type(q.get('reverse')) is bool
        valid = valid and isinstance(weights, dict) and bool(weights)
        if valid:
            normalized = {normal_code(str(k)): v for k, v in weights.items()}
            valid = len(normalized) == len(weights) and all(k in declared and number(v) and 0 <= v <= 3 for k, v in normalized.items()) and any(v > 0 for v in normalized.values())
        if not valid:
            issues.append('Question IDs, scales, reverse flags and declared PO weights must be valid and unique'); continue
        seen.add(key)
        questions.append({'id': key, 'text': q['text'], 'minimum': low, 'maximum': high, 'step': step,
                          'reverse': q['reverse'], 'po_weights': normalized})
    return questions, list(dict.fromkeys(issues))


def score(survey, responses, declared, target=None):
    """Return aggregate evidence only; no respondent keys or individual ratings leave this function."""
    questions, issues = configuration(survey, declared)
    public = {k: survey.get(k) if isinstance(survey.get(k), str) else '' for k in ('title', 'period', 'category')}
    public.update(id=str(survey['_id']), programme_id=str(survey.get('programme_id') or ''),
                  batch_id=str(survey.get('batch_id') or ''), questions=[], po=[], issues=issues,
                  exclusions={}, valid_responses=None, submitted_responses=None, eligible_count=None,
                  response_rate=None, state='needs_configuration', scoring={k: survey['scoring'][k] for k in
                      ('version', 'normalization', 'aggregation', 'minimum_responses', 'minimum_response_rate')} if not issues else None)
    if issues:
        return public
    submitted = [r for r in responses if r.get('status') == 'submitted']
    keys = Counter(r.get('respondent_key') for r in submitted if isinstance(r.get('respondent_key'), str) and r['respondent_key'].strip())
    exclusions = Counter(); valid = []; item_values = {q['id']: [] for q in questions}
    for r in responses:
        if r.get('status') != 'submitted': exclusions['not_submitted'] += 1; continue
        key = r.get('respondent_key')
        if not isinstance(key, str) or not key.strip(): exclusions['missing_respondent_key'] += 1; continue
        if keys[key] > 1: exclusions['duplicate_submission'] += 1; continue
        if r.get('eligible') is not True: exclusions['not_confirmed_eligible'] += 1; continue
        answers = r.get('ratings') if isinstance(r.get('ratings'), dict) else {}
        usable = False
        for q in questions:
            value = answers.get(q['id'])
            if value is None: exclusions['missing_item'] += 1; continue
            if not number(value) or not q['minimum'] <= value <= q['maximum'] or abs((value-q['minimum'])/q['step']-round((value-q['minimum'])/q['step'])) > 1e-8:
                exclusions['invalid_item'] += 1; continue
            value = q['minimum']+round((value-q['minimum'])/q['step'])*q['step']
            item_values[q['id']].append((key, value)); usable = True
        if usable: valid.append(key)
        else: exclusions['no_valid_items'] += 1
    c = survey['scoring']; count = len(valid); invited = survey.get('eligible_count')
    invited = invited if number(invited) and int(invited) == invited and invited >= max(count, 1) else None
    rate = count/invited*100 if invited else None
    coverage = count >= c['minimum_responses'] and rate is not None and rate >= c['minimum_response_rate']
    if not coverage: public['issues'].append('Response count or response-rate requirement is not met, or eligible population is unknown')
    # Suppress the entire survey's response evidence below the minimum, including exclusion counts.
    visible = count >= SMALL_GROUP
    public.update(state='ready' if coverage else 'provisional', valid_responses=count if visible else None,
                  submitted_responses=len(submitted) if visible else None, eligible_count=invited if visible else None,
                  response_rate=round(rate, 1) if visible and rate is not None else None,
                  exclusions=dict(exclusions) if visible else {}, low_number=visible and count < LOW_NUMBER)
    for q in questions:
        values = item_values[q['id']]; n = len(values); shown = n >= SMALL_GROUP
        raw_mean = sum(v for _, v in values)/n if n else None
        percent = (raw_mean-q['minimum'])/(q['maximum']-q['minimum'])*100 if n else None
        if percent is not None and q['reverse']: percent = 100-percent
        bins = Counter(v for _, v in values)
        histogram_safe = shown and all(n >= SMALL_GROUP for n in bins.values())
        distribution = [{'rating': q['minimum']+i*q['step'], 'count': bins.get(q['minimum']+i*q['step'], 0)} for i in range(round((q['maximum']-q['minimum'])/q['step'])+1)] if histogram_safe else None
        public['questions'].append({**q, 'responses': n if shown else None, 'percent': percent if shown else None,
                                    'state': 'low_n' if shown and n < LOW_NUMBER else 'ready' if shown else 'suppressed',
                                    'distribution': distribution})
    for code, statement in declared.items():
        mapped = [q for q in public['questions'] if q['po_weights'].get(code, 0) > 0]
        if not mapped: continue
        complete = all(q['percent'] is not None for q in mapped)
        # Do not release a partial PO mean: it can reveal a suppressed question through another PO.
        weight = sum(q['po_weights'][code] for q in mapped)
        percent = sum(q['percent']*q['po_weights'][code] for q in mapped)/weight if complete else None
        respondent_count = len({key for q in mapped for key, _ in item_values[q['id']]})
        ready = complete and coverage and all(len(item_values[q['id']]) >= c['minimum_responses'] and invited and len(item_values[q['id']])/invited*100 >= c['minimum_response_rate'] for q in mapped)
        public['po'].append({'code': code, 'statement': statement, 'percent': round(percent, 2) if percent is not None else None,
                             'responses': respondent_count if complete else None, 'weight': weight,
                             'question_ids': [q['id'] for q in mapped], 'state': 'ready' if ready else 'provisional' if complete else 'suppressed',
                             'low_number': complete and respondent_count < LOW_NUMBER,
                             'met': percent >= target if ready and target is not None else None})
    if not visible: public['state'] = 'suppressed'
    elif any(p['state'] != 'ready' for p in public['po']):
        public['state'] = 'provisional'
        public['issues'].append('One or more mapped questions have suppressed evidence or do not meet the configured response coverage')
    return public


async def build(db, institute, programme=None, batch=None, semester=None):
    base = await catalogue(db, institute, programme=programme, batch=batch, semester=semester)
    active = {'institute_id': institute, 'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}}
    programmes = await db['programmeDetails'].find(active, {'po': 1, 'pso': 1}).to_list(None)
    declared = {}
    for p in programmes:
        families, states = definitions(p)
        declared[str(p['_id'])] = {normal_code(x['code']): x['statement'] for x in families['PO']} if states['PO'] == 'documented' else {}
    targets = await saved.get_targets(db, institute)
    target_record = targets.get('indirect_po_attainment'); target = target_record.get('value') if target_record else None
    query = dict(active)
    if programme: query['programme_id'] = ObjectId(programme)
    if batch: query['batch_id'] = ObjectId(batch)
    if semester: query['semester'] = semester
    surveys = await db['indirectSurveys'].find(query).limit(1001).to_list(1001)
    if len(surveys) > 1000: raise HTTPException(400, 'Select a smaller scope: at most 1000 surveys per snapshot')
    pmap = {x['id']: x['name'] for x in base['filters']['programmes']}
    bmap = {x['id']: x for x in base['filters']['batches']}
    rows = []; source_exclusions = Counter()
    for survey in surveys:
        pid = str(survey.get('programme_id') or ''); bid = str(survey.get('batch_id') or '')
        # Do not trust source references across tenants or incompatible academic scopes.
        if pid not in pmap or bid not in bmap or bmap[bid].get('programme_id') != pid:
            source_exclusions['invalid_academic_scope'] += 1; continue
        responses = await db['indirectSurveyResponses'].find({**active, 'survey_id': survey['_id']},
            {'status': 1, 'eligible': 1, 'respondent_key': 1, 'ratings': 1}).limit(100001).to_list(100001)
        if len(responses) > 100000: raise HTTPException(400, 'Survey exceeds the supported response limit')
        row = score(survey, responses, declared.get(pid, {}), target)
        if not all(isinstance(survey.get(k), str) and 0 < len(survey[k].strip()) <= (200 if k=='title' else 100) for k in ('title','period','category')) or not declared.get(pid):
            row.update(state='needs_configuration', questions=[], po=[], valid_responses=None, exclusions={})
            row['issues'].append('Programme PO definitions, period and respondent category are required')
        rows.append({**row, 'programme': pmap[pid], 'batch': bmap[bid]['name']})
    legacy = await db['newsavedDocs'].count_documents({**query, 'is_course_exit_summary': True})
    return {**{k: base[k] for k in ('institute', 'filters', 'scope', 'scope_labels')},
            'generated_at': datetime.now(timezone.utc).isoformat(), 'method': METHOD, 'rules': 'indirect-po-v1',
            'target': target, 'target_record': target_record, 'surveys': rows, 'legacy_course_exit_records': legacy,
            'source_exclusions': dict(source_exclusions),
            'source': 'Explicit questionnaire-to-PO mappings; course-exit CO proxies are not configured'}


async def calculate(db, job, revision, commit):
    institute = ObjectId(job['institute_id']); scope = {k: job.get(k) for k in ('programme', 'batch', 'semester')}
    report = await build(db, institute, **scope)
    updated = await report_jobs.collection(db).update_one(report_jobs.ownership(job), {'$set': {'progress': {'processed': len(report['surveys']), 'total': len(report['surveys'])}}})
    if updated.matched_count != 1: raise report_jobs.LeaseLost()
    generation = await report_store.reserve(db, institute, job['scope_key'], scope, KIND)
    await report_store.publish(db, institute, job['scope_key'], generation, report, commit=commit, source_revision=revision, report_type=KIND)


async def read(db, institute, programme=None, batch=None, semester=None, report_id=None, rebuild=False):
    return await saved.read(db, institute, programme, batch, semester, report_id, rebuild, kind=KIND)


def view(report, period=None, category=None, survey=None, search='', page=1, export=False):
    rows = [r for r in report['surveys'] if (not period or r['period'] == period) and (not category or r['category'] == category)]
    if survey: rows = [r for r in rows if r['id'] == survey]
    needle = search.strip().casefold()
    rows = [r for r in rows if not needle or needle in ' '.join(str(r.get(k) or '') for k in ('title', 'programme', 'batch', 'period', 'category')).casefold()]
    cells = [p for r in rows for p in r['po']]
    pages = max(1, math.ceil(len(rows)/8)); page = min(page, pages)
    return {**{k: v for k, v in report.items() if k != 'surveys'},
            'options': {'periods': sorted({r['period'] for r in report['surveys'] if isinstance(r['period'], str)}),
                        'categories': sorted({r['category'] for r in report['surveys'] if isinstance(r['category'], str)}),
                        'surveys': [{'id': r['id'], 'name': r['title']} for r in report['surveys']]},
            'selection': {'period': period, 'category': category, 'survey': survey, 'search': search},
            'summary': {'surveys': len(rows), 'valid_responses': sum(r['valid_responses'] or 0 for r in rows) if rows and all(r['valid_responses'] is not None for r in rows) else None,
                        'assessed': sum(p['percent'] is not None for p in cells),
                        'met': sum(p['met'] is True for p in cells) if report['target'] is not None else None,
                        'attention': sum(r['state'] != 'ready' for r in rows)},
            'surveys': {'items': rows if export else rows[(page-1)*8:page*8], 'total': len(rows), 'page': page, 'pages': pages}}


def workbook(data):
    book = Workbook(); sheet = book.active; sheet.title = 'Survey PO results'
    def append(sheet, values):
        sheet.append(values)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str): cell.data_type = 's'
    append(sheet, ['Programme', 'Batch', 'Period', 'Category', 'Survey', 'PO', 'Score %', 'Target %', 'Met', 'State', 'Valid respondents'])
    evidence = book.create_sheet('Question evidence')
    append(evidence, ['Survey', 'Question', 'Text', 'Minimum', 'Maximum', 'Step', 'Reverse', 'PO weights', 'Responses', 'Score %', 'State', 'Rating distribution'])
    checks = book.create_sheet('Coverage and exclusions')
    append(checks, ['Survey', 'State', 'Valid submissions', 'Submitted', 'Eligible population', 'Response rate %', 'Issues', 'Exclusions'])
    for r in data['surveys']['items']:
        for p in r['po']:
            append(sheet, [r['programme'], r['batch'], r['period'], r['category'], r['title'], p['code'], p['percent'], data['target'], p['met'], p['state'], p['responses']])
        for q in r['questions']:
            append(evidence, [r['title'], q['id'], q['text'], q['minimum'], q['maximum'], q['step'], q['reverse'], str(q['po_weights']), q['responses'], q['percent'], q['state'], str(q['distribution']) if q['distribution'] is not None else 'Suppressed'])
        append(checks, [r['title'], r['state'], r['valid_responses'], r['submitted_responses'], r['eligible_count'], r['response_rate'], '; '.join(r['issues']), str(r['exclusions'])])
    method = book.create_sheet('Method')
    for key in ('report_id', 'institute', 'generated_at', 'rules', 'scope_labels', 'selection', 'target_record', 'method', 'source', 'legacy_course_exit_records', 'source_exclusions'):
        append(method, [key, str(data.get(key))])
    for ws in book:
        ws.freeze_panes = 'A2'; ws.auto_filter.ref = ws.dimensions
        for col in ws.columns: ws.column_dimensions[col[0].column_letter].width = min(55, max(18, max(len(str(c.value or '')) for c in col)+2))
    output = io.BytesIO(); book.save(output); return output.getvalue()


def pdf_html(data):
    esc = lambda v: html.escape(str(v if v is not None else '—'))
    sections = []
    for r in data['surveys']['items']:
        rows = ''.join('<tr>'+''.join(f'<td>{esc(v)}</td>' for v in (p['code'], p['percent'], data['target'], p['met'], p['state'], p['responses']))+'</tr>' for p in r['po'])
        questions = ''.join(f"<tr><td>{esc(q['id'])}: {esc(q['text'])}</td><td>{esc(q['minimum'])}–{esc(q['maximum'])}; step {esc(q['step'])}; reverse {esc(q['reverse'])}<br>{esc(q['po_weights'])}</td><td>{esc(q['percent'])}% / n={esc(q['responses'])}<br>{esc(q['distribution']) if q['distribution'] is not None else 'Distribution suppressed'}</td></tr>" for q in r['questions'])
        sections.append(f"<h2>{esc(r['title'])}</h2><p>{esc(r['programme'])} · {esc(r['batch'])} · {esc(r['period'])} · {esc(r['category'])}</p><p>State: {esc(r['state'])}; valid submissions: {esc(r['valid_responses'])}; submitted: {esc(r['submitted_responses'])}; eligible: {esc(r['eligible_count'])}; response rate: {esc(r['response_rate'])}%</p><p>{esc('; '.join(r['issues']))} · Exclusions: {esc(r['exclusions'])}</p><table><thead><tr><th>PO</th><th>Score %</th><th>Target %</th><th>Met</th><th>State</th><th>Respondents</th></tr></thead><tbody>{rows}</tbody></table><table><thead><tr><th>Question</th><th>Scoring and weights</th><th>Evidence</th></tr></thead><tbody>{questions}</tbody></table>")
    return f"<html><head><meta charset='utf-8'><style>@page{{size:A4 landscape;margin:14mm}}body{{font:11px Arial;color:#253e50}}table{{border-collapse:collapse;width:100%;margin:12px 0}}td,th{{border:1px solid #ccd7df;padding:6px;text-align:left;overflow-wrap:anywhere}}thead{{display:table-header-group}}tr{{break-inside:avoid}}h2{{margin-top:24px}}p{{line-height:1.5}}</style></head><body><h1>Indirect PO Attainment</h1><p>{esc(data['institute'])} · Snapshot {esc(data.get('report_id'))} · {esc(data['generated_at'])}</p><p>Scope: {esc(data['scope_labels'])}; selection: {esc(data['selection'])}</p><p>{esc(data['method'])}</p><p>Target: {esc(data['target_record'])}; legacy course-exit records excluded: {esc(data['legacy_course_exit_records'])}</p>{''.join(sections) or '<p>No configured survey data in this scope.</p>'}</body></html>"
