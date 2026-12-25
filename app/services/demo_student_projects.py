"""Seed realistic team projects for one college's project courses, through the register's own validation rules.

Each course offering's roster is split into teams of four with a title, a faculty guide and weighted milestones whose
criteria cover the course's own COs. Marks follow each student's semester mark in that course (or their average) plus
a shared team effect, so the register agrees with the other reports. Finished semesters are fully evaluated; the
running semester has its first milestones marked; a semester that has not started is only allocated. Every record
carries `seed_id`, so the whole seed can be removed again, and real projects are never touched.
"""
import hashlib
import random
from datetime import date, timedelta

from app.services.seeded_answers import base_for

SEED = 'du-student-projects-20261221-v1'
TEAM = 4
TOPICS = (
    'Crop Yield Prediction from Satellite and Weather Data', 'Hospital Readmission Risk Prediction',
    'Real-time Traffic Flow Forecasting', 'Fake News Detection with Transformers', 'Credit Card Fraud Detection',
    'Customer Churn Prediction for Telecom', 'Sentiment Analysis of Product Reviews', 'Movie Recommendation with Hybrid Filtering',
    'Air Quality Forecasting for Indian Cities', 'Diabetic Retinopathy Screening from Fundus Images',
    'Electricity Demand Forecasting for a Smart Grid', 'Resume Screening and Job Matching', 'Handwritten Hindi Digit Recognition',
    'Stock Volatility Modelling with Deep Learning', 'Groundwater Level Prediction', 'Sign Language Recognition from Video',
    'Predictive Maintenance of Industrial Motors', 'Student Performance Early Warning System',
    'Road Accident Hotspot Analysis', 'Question Answering over College Handbooks', 'Retail Basket Analysis and Bundling',
    'Object Detection for Drone Images', 'Loan Default Risk Scoring', 'Speech Emotion Recognition',
    'Flood Risk Mapping with Remote Sensing', 'Plant Disease Detection on Mobile', 'Dynamic Pricing for Cab Services',
    'Medical Report Summarisation', 'Energy Theft Detection from Smart Meters', 'Language Identification for Code-mixed Text',
)
SHORT = (('proposal', 'Proposal and problem definition', 20, (('scope', 'Problem scope and objectives', 10), ('survey', 'Literature survey', 10))),
         ('build', 'Design and implementation', 50, (('design', 'Solution design', 20), ('code', 'Working implementation', 30))),
         ('final', 'Report, demo and viva', 30, (('report', 'Report quality', 15), ('viva', 'Demonstration and viva', 15))))
LONG = (('survey', 'Problem definition and literature survey', 15, (('scope', 'Problem scope and objectives', 10), ('review', 'Literature review', 10))),
        ('design', 'Methodology and design', 25, (('method', 'Methodology', 15), ('data', 'Data collection and preparation', 10))),
        ('build', 'Implementation and evaluation', 35, (('code', 'Working implementation', 20), ('eval', 'Results and evaluation', 15))),
        ('final', 'Final report, demo and viva', 25, (('report', 'Report quality', 15), ('viva', 'Demonstration and viva', 15))))


def _rng(*parts):
    return random.Random(':'.join([SEED, *map(str, parts)]))


def semester_dates(start_year, semester):
    """First and last day of a semester: odd semesters July-December, even January-June, from the July of start_year."""
    year = start_year + (semester - 1) // 2
    return (date(year, 7, 15), date(year, 12, 15)) if semester % 2 else (date(year + 1, 1, 5), date(year + 1, 6, 5))


def milestones_for(semester, codes):
    """The milestone plan, its criteria spread over the course's COs in order."""
    plan, index, out = LONG if semester >= 8 else SHORT, 0, []
    for mid, label, weight, criteria in plan:
        rows = []
        for cid, text, maximum in criteria:
            rows.append({'id': cid, 'label': text, 'max_marks': maximum, 'co_code': codes[index % len(codes)]})
            index += 1
        out.append({'id': mid, 'label': label, 'weight': weight, 'criteria': rows})
    return out


def stage(start_year, semester, today):
    """How far the course has got: how many milestones are marked, out of the plan. None for not started."""
    first, last = semester_dates(start_year, semester)
    total = len(LONG if semester >= 8 else SHORT)
    if today < first:
        return None
    if today > last:
        return total
    return min(total - 1, max(1, round((today - first) / (last - first) * total)))


def plan_course(subject, ctx, start_year, tables, today):
    """Project payloads for one offering, ready for ProjectWrite; marks only for the milestones reached."""
    codes = [c['code'] for c in ctx['cos'] if c['code']]
    students = sorted(ctx['students'], key=lambda s: s['enrollment_no'])
    if not codes or not students or not ctx['guides']:
        return []
    key = f"{subject['subject_code']}:{subject['semester']}:{start_year}"
    topics = _rng('topics', key).sample(TOPICS, k=min(len(TOPICS), -(-len(students) // TEAM)))
    guides = [g['id'] for g in ctx['guides'] if g['name'] != 'Name not recorded'] or [g['id'] for g in ctx['guides']]
    _rng('guides', key).shuffle(guides)
    reached = stage(start_year, subject['semester'], today)
    # Before the semester starts a project is only allocated: no marking plan yet, so nothing looks half-assessed.
    milestones = [] if reached is None else milestones_for(subject['semester'], codes)
    first, last = semester_dates(start_year, subject['semester'])
    out = []
    for team in range(0, len(students), TEAM):
        members, n = students[team:team + TEAM], team // TEAM
        effect = _rng('team', key, n).gauss(2, 5)
        marks = []
        for s in members:
            base = base_for(tables, s['enrollment_no'], subject['subject_code'], subject['semester'])
            base = 68 if base is None else base
            for m in milestones[:reached or 0]:
                for c in m['criteria']:
                    chance = _rng('mark', key, s['enrollment_no'], m['id'], c['id']).gauss(0, 5)
                    pct = max(20.0, min(99.0, base + effect + chance))
                    marks.append({'student_id': s['id'], 'milestone_id': m['id'], 'criterion_id': c['id'],
                                  'marks': round(c['max_marks'] * pct / 100 * 2) / 2})
        out.append({'client_id': hashlib.md5(f'{SEED}:{key}:{n}'.encode()).hexdigest(), 'context_token': ctx['context_token'],
                    'revision': 0, 'title': topics[n % len(topics)], 'kind': 'project', 'team_name': f'Team {n + 1}',
                    'guide_id': guides[n % len(guides)], 'member_ids': [s['id'] for s in members],
                    'start_date': first.isoformat(), 'due_date': (last - timedelta(days=10)).isoformat(),
                    'milestones': milestones, 'marks': marks, 'note': ''})
    return out
