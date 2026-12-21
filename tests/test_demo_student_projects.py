"""Seeded student projects: they pass the register's own validation, cover the whole roster once, follow the calendar,
and repeat exactly for the same seed. No database, no network."""
from collections import Counter
from datetime import date

import pytest

from app.services import demo_student_projects as demo, seeded_answers, student_projects as sp

SUBJECT = {'subject_code': 'DS801', 'semester': 8}


def context(n=60, cos=('CO1', 'CO2', 'CO3')):
    return {'context_token': 'a' * 64, 'cos': [{'code': c, 'description': c} for c in cos],
            'guides': [{'id': f'g{i}', 'name': f'Dr. {i}'} for i in range(5)],
            'students': [{'id': f's{i:03d}', 'name': f'Student {i}', 'roll_no': '', 'enrollment_no': f'DS210{i:02d}'} for i in range(n)]}


def tables(marks=70):
    return seeded_answers.bases([{'student_id': f'DS210{i:02d}', 'semester_no': 8,
                                  'subjects': [{'subject_code': 'DS801', 'marks': marks}]} for i in range(60)], [])


def plan(today=date(2026, 12, 21), subject=SUBJECT, ctx=None, start=2021, marks=70):
    return demo.plan_course(subject, ctx or context(), start, tables(marks), today)


def test_every_project_passes_the_registers_own_validation():
    ctx = context()
    for payload in plan(ctx=ctx):
        sp.validate(sp.ProjectWrite.model_validate(payload), ctx)


def test_the_whole_roster_is_covered_exactly_once_with_distinct_titles():
    projects = plan()
    members = Counter(m for p in projects for m in p['member_ids'])
    assert len(projects) == 15 and len(members) == 60 and set(members.values()) == {1}
    assert len({p['title'] for p in projects}) == 15 and len({p['client_id'] for p in projects}) == 15


@pytest.mark.parametrize('start,status', [(2021, 'evaluated'), (2023, 'allocated')])
def test_progress_follows_the_calendar(start, status):
    results = [sp.calculate({**p, 'outcome_definitions': []}) for p in plan(start=start)]
    assert {r['status'] for r in results} == {status}


def test_a_running_semester_is_partly_marked():
    results = [sp.calculate({**p, 'outcome_definitions': []}) for p in plan(today=date(2025, 4, 1))]
    assert {r['status'] for r in results} == {'in_progress'} and any(p['marks'] for p in plan(today=date(2025, 4, 1)))


def test_marks_follow_the_students_semester_result():
    mean = lambda ps: sum(sp.calculate({**p, 'outcome_definitions': []})['team_mean'] for p in ps) / len(ps)
    assert mean(plan(marks=85)) > mean(plan(marks=55)) + 15


def test_the_same_seed_gives_the_same_projects():
    assert plan() == plan()


def test_nothing_is_made_without_students_outcomes_or_guides():
    assert plan(ctx=context(n=0)) == [] and plan(ctx=context(cos=())) == [] and plan(ctx={**context(), 'guides': []}) == []
