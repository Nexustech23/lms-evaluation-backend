"""The Faculty Teaching Load PDF in plain words: English, Hindi or Bengali."""
import html

# key: (English, Hindi, Bengali)
TEXT = {
    'title': ('Faculty Teaching Load', 'संकाय शिक्षण भार', 'শিক্ষকের শিক্ষণ কাজের ভার'),
    'session': ('Session', 'सत्र', 'সেশন'),
    'current': ('Current semester on {date}', '{date} को वर्तमान सेमेस्टर', '{date} তারিখে বর্তমান সেমেস্টার'),
    'all_sessions': ('All sessions', 'सभी सत्र', 'সব সেশন'),
    'left_out': ('Courses left out (semester not known)', 'शामिल नहीं किए गए विषय (सेमेस्टर पता नहीं)',
                 'বাদ দেওয়া কোর্স (সেমেস্টার জানা নেই)'),
    'programme': ('Programme', 'कार्यक्रम', 'প্রোগ্রাম'), 'department': ('Department', 'विभाग', 'বিভাগ'),
    'batch': ('Batch', 'बैच', 'ব্যাচ'), 'semester': ('Semester', 'सेमेस्टर', 'সেমেস্টার'),
    'teacher': ('Teacher', 'शिक्षक', 'শিক্ষক'), 'search': ('Search', 'खोज', 'খোঁজা'),
    'status': ('Course status', 'विषय की स्थिति', 'কোর্সের অবস্থা'), 'all': ('All', 'सभी', 'সব'),
    'assigned': ('Has a teacher', 'शिक्षक है', 'শিক্ষক আছেন'), 'unassigned': ('No teacher', 'शिक्षक नहीं', 'শিক্ষক নেই'),
    'unresolved': ('Teacher link not valid', 'शिक्षक लिंक मान्य नहीं', 'শিক্ষকের লিংক সঠিক নয়'),
    'gaps': ('Needs a teacher', 'शिक्षक चाहिए', 'শিক্ষক দরকার'),
    'totals': ('Totals', 'कुल योग', 'মোট'), 'whole': ('All courses shown on the page', 'पृष्ठ के सभी विषय', 'পৃষ্ঠার সব কোর্স'),
    'matching': ('Courses in this file', 'इस फ़ाइल के विषय', 'এই ফাইলের কোর্স'), 'courses': ('Courses', 'विषय', 'কোর্স'),
    'with_teacher': ('With a teacher', 'शिक्षक वाले', 'শিক্ষক আছেন'), 'teachers': ('Teachers', 'शिक्षक', 'শিক্ষক'),
    'periods': ('Periods', 'पीरियड', 'পিরিয়ড'), 'credits': ('Credits', 'क्रेडिट', 'ক্রেডিট'),
    'load': ('Load of each teacher', 'हर शिक्षक का भार', 'প্রতি শিক্ষকের কাজের ভার'),
    'code': ('Employee code', 'कर्मचारी कोड', 'কর্মী কোড'), 'designation': ('Designation', 'पदनाम', 'পদ'),
    'departments': ('Department of courses', 'विषयों का विभाग', 'কোর্সের বিভাগ'),
    'subjects': ('Different subjects', 'अलग-अलग विषय', 'আলাদা বিষয়'),
    'free': ('Teachers without courses (whole college)', 'बिना विषय वाले शिक्षक (पूरा कॉलेज)', 'কোর্স নেই এমন শিক্ষক (পুরো কলেজ)'),
    'course': ('Course', 'विषय', 'কোর্স'), 'please_check': ('Please check', 'कृपया जाँचें', 'যাচাই করুন'),
    'zero': ('0 {field}', '0 {field}', '0 {field}'), 'missing': ('No {field}', '{field} दर्ज नहीं', '{field} নথিভুক্ত নয়'),
    'invalid': ('{field} not valid', '{field} सही नहीं', '{field} সঠিক নয়'),
    'inactive': ('Inactive profile', 'निष्क्रिय प्रोफ़ाइल', 'নিষ্ক্রিয় প্রোফাইল'),
    'no_name': ('Name not recorded', 'नाम दर्ज नहीं', 'নাম নথিভুক্ত নয়'), 'none': ('Nothing to show.', 'दिखाने को कुछ नहीं।', 'দেখানোর কিছু নেই।'),
    'how': ('How this works', 'यह कैसे काम करता है', 'এটি কীভাবে কাজ করে'),
    'note_session': ('The current semester comes from the batch start year, or the year in the batch name. A college year starts in July and has two semesters.',
                     'वर्तमान सेमेस्टर बैच के शुरू वर्ष या बैच के नाम के वर्ष से निकलता है। कॉलेज वर्ष जुलाई से शुरू होता है और उसमें दो सेमेस्टर होते हैं।',
                     'বর্তমান সেমেস্টার ব্যাচের শুরুর বছর বা ব্যাচের নামের বছর থেকে আসে। কলেজের বছর জুলাইয়ে শুরু হয় এবং তাতে দুটি সেমেস্টার থাকে।'),
    'note_count': ('Each saved course is counted once. The same subject in two batches is two courses.',
                   'हर सहेजा विषय एक बार गिना जाता है। दो बैच में वही विषय दो गिने जाते हैं।',
                   'প্রতিটি সংরক্ষিত কোর্স একবার গোনা হয়। দুই ব্যাচে একই বিষয় দুটি কোর্স।'),
    'note_periods': ('Periods are shown as saved. The system does not say if they are weekly, and they are not delivered hours. Missing values are left out. A 0 may mean it was left blank.',
                     'पीरियड जैसे सहेजे हैं वैसे ही दिखते हैं। सिस्टम नहीं बताता कि वे साप्ताहिक हैं या नहीं, और ये पढ़ाए गए घंटे नहीं हैं। खाली मान नहीं जोड़े जाते। 0 का अर्थ खाली छोड़ा गया भी हो सकता है।',
                     'পিরিয়ড যেমন সংরক্ষিত তেমনই দেখানো হয়। সিস্টেম বলে না সেগুলি সাপ্তাহিক কি না, এবং এগুলি পড়ানো ঘণ্টা নয়। ফাঁকা মান যোগ হয় না। 0 মানে ফাঁকা রাখা হতে পারে।'),
}
LANGUAGES = ('en', 'hi', 'bn')


def pdf_html(report, lang='en'):
    column = LANGUAGES.index(lang) if lang in LANGUAGES else 0

    def t(key, **values):
        return TEXT[key][column].format(**values)

    def e(value):
        return html.escape(str(value if value is not None and value != '' else '-'))

    def table(headers, rows):
        body = ''.join('<tr>' + ''.join(f'<td>{e(v)}</td>' for v in row) + '</tr>' for row in rows)
        return ('<table><thead><tr>' + ''.join(f'<th>{e(t(h))}</th>' for h in headers) + '</tr></thead><tbody>'
                + (body or f'<tr><td colspan="{len(headers)}">{e(t("none"))}</td></tr>') + '</tbody></table>')

    def all_or(value):
        return t('all') if value in (None, '', 'All') else value

    session, labels, selection = report['session'], report['scope_labels'], report['selection']
    current = session['mode'] == 'current'
    scope = [('session', t('current', date=session['date']) if current else t('all_sessions')),
             *[(key, all_or(labels[key])) for key in ('programme', 'department', 'batch', 'semester')]]
    if current and session['unknown_courses']:
        scope.append(('left_out', session['unknown_courses']))
    if selection['faculty']:
        scope.append(('teacher', selection['faculty_name']))
    if selection['search']:
        scope.append(('search', selection['search']))
    if selection['status'] != 'all':
        scope.append(('status', t(selection['status'])))
    details = []
    for r in report['courses']['items']:
        if r['allocation'] == 'assigned':
            staff = '\n'.join(filter(None, [r['faculty_name'] or t('no_name'), r['employee_code'], r['inactive'] and t('inactive')]))
        else:
            staff = t(r['allocation'])
        # A subject may really carry no credits, so only a 0 in periods is asked about.
        checks = [t(r[f'{field}_status'], field=t(field)) for field in ('credits', 'periods')
                  if r[f'{field}_status'] in ('missing', 'invalid') or field == 'periods' and r['periods_status'] == 'zero']
        details.append(['\n'.join(filter(None, [r['name'], r['code']])), r['department'], r['batch'], r['semester'], staff,
                        r['credits'], r['periods'], '\n'.join(checks)])
    return (f'<!doctype html><html lang="{LANGUAGES[column]}"><head><meta charset="utf-8"><style>@page{{size:A4 landscape}}'
        'body{font:10px Arial,"Noto Sans","Nirmala UI","Noto Sans Devanagari","Noto Sans Bengali",FreeSans,sans-serif;color:#20364a}'
        'table{width:100%;border-collapse:collapse;margin:10px 0 14px}th,td{border:1px solid #d9e0e7;padding:5px;text-align:left;'
        'vertical-align:top;white-space:pre-line;overflow-wrap:break-word}th{background:#f1f5f9}thead{display:table-header-group}'
        'tr{break-inside:avoid}h2{font-size:15px;margin:14px 0 8px;break-after:avoid}li{margin:3px 0}</style></head><body>'
        f'<h1>{e(t("title"))}</h1><p>{e(report["institute"])} · {e(report["generated_at"][:16].replace("T", " "))} UTC</p>'
        f'<p>{e(" · ".join(f"{t(key)}: {value}" for key, value in scope))}</p>'
        + f'<h2>{e(t("totals"))}</h2>' + table(['totals', 'courses', 'with_teacher', 'gaps', 'teachers', 'periods'],
            [[t(name), r['courses'], r['assigned'], r['gaps'], r['faculty'], r['assigned_periods']]
             for name, r in (('whole', report['summary']), ('matching', report['matching_summary']))])
        + f'<h2>{e(t("load"))}</h2>' + table(['teacher', 'code', 'departments', 'courses', 'subjects', 'credits', 'periods'],
            [[r['name'] or t('no_name'), r['employee_code'], ', '.join(r['departments']), r['courses'], r['subjects'],
              r['credits'], r['periods']] for r in report['matching_faculty']])
        + f'<h2>{e(t("free"))}</h2>' + table(['teacher', 'code', 'designation'],
            [[r['name'] or t('no_name'), r['employee_code'], r['designation']] for r in report['free_faculty']])
        + f'<h2>{e(t("courses"))}</h2>' + table(['course', 'department', 'batch', 'semester', 'teacher', 'credits', 'periods', 'please_check'], details)
        + f'<h2>{e(t("how"))}</h2><ul>' + ''.join(f'<li>{e(t(k))}</li>' for k in ('note_session', 'note_count', 'note_periods'))
        + '</ul></body></html>')
