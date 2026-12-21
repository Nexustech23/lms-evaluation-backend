"""Tidy one college's seeded course outcomes (CO register).

Only seeded text is changed, on active courses of that college:
  * CO statements that are the generic five-line template ("Explain the fundamental concepts of X." ...) or start with
    "[DEMO]" are replaced with course-specific statements (Bloom order Understand, Apply, Analyse, Evaluate, Create).
    Statements a person wrote are never touched.
  * "[DEMO]" / "DEMO " is removed from CO register topics and units, course names ending "(Demo)" and codes ending "-DEMO".
  * Seeded courses with no review date get the same review dates as the college's other courses.
The change history (co_register_history) is left as it is. Every original value is backed up first; --restore puts it back.

    python scripts/refresh_seeded_course_outcomes.py --institute <id>                              # dry run
    python scripts/refresh_seeded_course_outcomes.py --institute <id> --apply --backup <file.json>
    python scripts/refresh_seeded_course_outcomes.py --restore <file.json>
"""
import argparse
import asyncio
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bson import ObjectId, json_util  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from app.core.config import settings  # noqa: E402

REVIEWED_ON, REVIEW_DUE = '2026-12-06', '2027-06-06'
TEMPLATE = ['Explain the fundamental concepts of {n}.', 'Apply the core techniques of {n}.', 'Analyse and compare approaches in {n}.',
            'Evaluate the performance and limitations of {n}.', 'Design and develop solutions using {n}.']

STATEMENTS = {
    'Engineering Mathematics I': ['Explain limits, continuity and differentiability of functions of one variable.',
        'Apply differentiation and mean value theorems to curve tracing and optimisation problems.',
        'Analyse definite integrals to compute areas, volumes and lengths of curves.',
        'Evaluate systems of linear equations using matrices, rank and eigenvalues.',
        'Formulate and solve first-order ordinary differential equations for engineering models.'],
    'Engineering Physics': ['Explain interference, diffraction and polarisation of light.',
        'Apply the principles of lasers and optical fibres to communication systems.',
        'Analyse simple quantum systems using the Schrödinger wave equation.',
        'Evaluate the electrical behaviour of semiconductors and p–n junctions.',
        'Design simple experiments to verify the laws of electromagnetism.'],
    'Programming for Problem Solving': ['Explain algorithms, flowcharts and the structure of a C program.',
        'Apply control statements and loops to solve computational problems in C.',
        'Analyse problems and break them into functions using arrays and strings.',
        'Evaluate programs that use pointers, structures and files for correctness.',
        'Develop modular C programs for real-world problems.'],
    'Basic Electrical Engineering': ["Explain the basic laws of DC circuits, including Ohm's and Kirchhoff's laws.",
        'Apply network theorems to simplify and solve DC circuits.',
        'Analyse single-phase AC circuits using phasors and power factor.',
        'Evaluate the performance of single-phase transformers through efficiency and regulation.',
        'Design simple domestic wiring and safety arrangements for electrical loads.'],
    'Engineering Graphics': ['Explain drawing standards, scales and the principles of projection.',
        'Apply orthographic projection to draw points, lines, planes and solids.',
        'Analyse sections of solids and develop their lateral surfaces.',
        'Evaluate isometric and orthographic views for consistency and accuracy.',
        'Create engineering drawings of simple components using CAD software.'],
    'Communication Skills': ['Explain the process of communication and the common barriers to it.',
        'Apply listening and speaking skills in group discussions and conversations.',
        'Analyse technical texts for main ideas, structure and vocabulary.',
        'Evaluate letters, emails and reports for clarity, tone and correctness.',
        'Prepare and deliver effective technical presentations.'],
    'Data Structures': ['Explain abstract data types and how arrays and linked lists represent them.',
        'Apply stacks and queues to problems such as expression evaluation and scheduling.',
        'Analyse operations on binary trees and binary search trees.',
        'Evaluate graph traversal, hashing and sorting techniques by time and space complexity.',
        'Design efficient data structures for a given application.'],
    'Digital Logic Design': ['Explain number systems, codes and Boolean algebra.',
        'Apply Karnaugh maps to minimise logic functions.',
        'Analyse combinational circuits such as adders, multiplexers and decoders.',
        'Evaluate sequential circuits built from flip-flops, counters and registers.',
        'Design digital circuits for given specifications using standard components.'],
    'Engineering Chemistry': ['Explain water hardness and methods of water treatment.',
        'Apply electrochemical principles to batteries and corrosion control.',
        'Analyse the structure and properties of polymers and engineering materials.',
        'Evaluate fuels by calorific value and combustion characteristics.',
        'Propose suitable materials for engineering applications based on their chemistry.'],
    'Engineering Mathematics II': ['Explain partial derivatives and functions of several variables.',
        'Apply multiple integrals to compute areas, volumes and centres of mass.',
        'Analyse vector fields using gradient, divergence, curl and the integral theorems.',
        'Evaluate linear differential equations using Laplace transforms.',
        'Formulate periodic functions as Fourier series for engineering problems.'],
    'Environmental Studies': ['Explain the structure and function of ecosystems.',
        'Apply principles of resource conservation to everyday and engineering practice.',
        'Analyse threats to biodiversity and methods of conservation.',
        'Evaluate the causes, effects and control of environmental pollution.',
        'Propose sustainable solutions to local environmental problems.'],
    'Object Oriented Programming': ['Explain classes, objects, encapsulation and abstraction.',
        'Apply constructors, overloading and access control in programs.',
        'Analyse class hierarchies built with inheritance and polymorphism.',
        'Evaluate programs for correct use of exceptions, templates and files.',
        'Design object-oriented solutions to real-world problems.'],
    'Computer Organization': ['Explain the basic structure of a computer and how data is represented.',
        'Apply instruction formats and addressing modes to write simple assembly programs.',
        'Analyse the design of the control unit and instruction pipelining.',
        'Evaluate memory hierarchy designs using cache and virtual memory performance.',
        'Design simple input/output and interrupt handling schemes.'],
    'Database Management Systems': ['Explain database concepts, architecture and the ER model.',
        'Apply SQL to create, query and update relational databases.',
        'Analyse relational schemas using functional dependencies and normal forms.',
        'Evaluate transaction schedules for serialisability and recovery.',
        'Design a normalised database for a real-world application.'],
    'Design and Analysis of Algorithms': ['Explain asymptotic notation and methods for solving recurrences.',
        'Apply divide-and-conquer techniques to sorting and searching problems.',
        'Analyse greedy algorithms for correctness and efficiency.',
        'Evaluate dynamic programming and backtracking solutions to optimisation problems.',
        'Design efficient algorithms and recognise NP-complete problems.'],
    'Discrete Mathematics': ['Explain propositional logic, predicates and methods of proof.',
        'Apply sets, relations and functions to computing problems.',
        'Analyse counting problems using permutations, combinations and recurrences.',
        'Evaluate the properties of graphs and trees.',
        'Construct proofs about algebraic structures such as groups and lattices.'],
    'Probability and Statistics': ['Explain measures of central tendency and dispersion.',
        "Apply the rules of probability and Bayes' theorem to engineering problems.",
        'Analyse random variables using standard probability distributions.',
        'Evaluate hypotheses using appropriate statistical tests.',
        'Build regression models to predict outcomes from data.'],
    'Python for Data Science': ['Explain Python data types, control flow and functions.',
        'Apply NumPy arrays for vectorised numerical computation.',
        'Analyse data sets with pandas by cleaning, grouping and merging them.',
        'Evaluate data through visualisations built with Matplotlib and Seaborn.',
        'Develop an end-to-end exploratory data analysis in Python.'],
    'Computer Networks': ['Explain the OSI and TCP/IP reference models.',
        'Apply error detection and flow control techniques at the data link layer.',
        'Analyse IP addressing, subnetting and routing algorithms.',
        'Evaluate TCP and UDP for reliability and congestion control.',
        'Design a small network using application-layer protocols such as DNS and HTTP.'],
    'Data Visualization': ['Explain the principles of visual perception and good chart design.',
        'Apply suitable chart types to categorical, time-based and numerical data.',
        'Analyse data sets visually to find trends, outliers and relationships.',
        'Evaluate visualisations for accuracy, clarity and bias.',
        'Create interactive dashboards that tell a clear data story.'],
    'Linear Algebra for Data Science': ['Explain vectors, matrices and their operations.',
        'Apply Gaussian elimination to solve systems of linear equations.',
        'Analyse vector spaces using basis, rank and linear independence.',
        'Evaluate eigenvalues and eigenvectors in data science applications.',
        'Construct low-dimensional representations of data using SVD and PCA.'],
    'Machine Learning Fundamentals': ['Explain the types of machine learning and the learning workflow.',
        'Apply linear and logistic regression to prediction problems.',
        'Analyse classifiers such as decision trees, k-nearest neighbours and support vector machines.',
        'Evaluate models using cross-validation, precision, recall and ROC curves.',
        'Build an end-to-end machine learning pipeline for a real data set.'],
    'Operating Systems': ['Explain operating system structure, processes and threads.',
        'Apply CPU scheduling algorithms to given workloads.',
        'Analyse process synchronisation and deadlock handling.',
        'Evaluate memory management schemes, including paging and virtual memory.',
        'Design simple file system and disk scheduling strategies.'],
    'Software Engineering': ['Explain software process models and the software life cycle.',
        'Apply requirement-gathering techniques to prepare a software requirements specification.',
        'Analyse system designs using UML diagrams.',
        'Evaluate software through testing strategies and quality metrics.',
        'Plan and manage a software project using estimation and scheduling.'],
    'Big Data Analytics': ['Explain the characteristics of big data and its ecosystem.',
        'Apply MapReduce to process large data sets.',
        'Analyse data stored in NoSQL databases.',
        'Evaluate stream-processing approaches for real-time analytics.',
        'Design a scalable analytics pipeline for a business problem.'],
    'Cloud Computing': ['Explain cloud service and deployment models.',
        'Apply virtualisation and containers to deploy applications.',
        'Analyse cloud storage and database options for different workloads.',
        'Evaluate cloud security, cost and performance trade-offs.',
        'Design a cloud-based architecture for a given application.'],
    'Data Mining': ['Explain the data mining process and data preprocessing.',
        'Apply association rule mining using Apriori and FP-Growth.',
        'Analyse classification techniques for labelled data.',
        'Evaluate clustering results using internal and external measures.',
        'Develop a data mining solution, including outlier detection, for a real data set.'],
    'Deep Learning': ['Explain artificial neural networks and backpropagation.',
        'Apply optimisers and regularisation to train deep networks.',
        'Analyse convolutional neural networks for image tasks.',
        'Evaluate recurrent networks and LSTMs on sequence data.',
        'Design deep learning models using transfer learning for a real problem.'],
    'Natural Language Processing': ['Explain the stages of natural language processing and text preprocessing.',
        'Apply n-gram language models and part-of-speech tagging.',
        'Analyse sentence structure using syntactic parsing.',
        'Evaluate word embeddings and transformer models on language tasks.',
        'Build a language application such as a text classifier or chatbot.'],
    'Big Data Tools (Hadoop and Spark)': ['Explain the Hadoop ecosystem and the HDFS architecture.',
        'Apply MapReduce and YARN to run distributed jobs.',
        'Analyse data with Hive and Pig queries.',
        'Evaluate Spark RDDs and DataFrames against MapReduce for performance.',
        'Develop Spark SQL and streaming applications for large data sets.'],
    'Computer Vision': ['Explain image formation and basic image processing operations.',
        'Apply filtering and edge detection to images.',
        'Analyse feature detectors and descriptors for image matching.',
        'Evaluate segmentation and object detection methods.',
        'Design a computer vision system using deep learning.'],
    'Ethics in AI': ['Explain the major ethical theories and their relevance to AI.',
        'Apply fairness measures to detect bias in AI systems.',
        'Analyse privacy and data protection issues in AI applications.',
        'Evaluate AI systems for transparency, explainability and accountability.',
        'Propose responsible AI guidelines for an organisation.'],
    'Minor Project': ['Identify a real-world problem and explain its requirements.',
        'Apply a literature review to select a suitable approach.',
        'Analyse alternative designs and choose an appropriate one.',
        'Evaluate the implemented solution through systematic testing.',
        'Develop, document and present a working project solution.'],
    'Reinforcement Learning': ['Explain agents, environments and Markov decision processes.',
        'Apply dynamic programming to compute optimal policies.',
        'Analyse Monte Carlo and temporal-difference learning methods.',
        'Evaluate value-function approximation on large state spaces.',
        'Design deep reinforcement learning agents using policy gradients.'],
    'Time Series Analysis': ['Explain the components of a time series and stationarity.',
        'Apply smoothing methods to forecast simple series.',
        'Analyse series using autocorrelation and ARIMA models.',
        'Evaluate forecasts using error measures and backtesting.',
        'Build forecasting models with machine learning for real data.'],
    'minor project': ['Explain the project problem, its scope and its requirements.',
        'Apply suitable methods and tools to implement the project.',
        'Analyse and validate the project results against its objectives.'],
}


def strip_demo(text):
    if not isinstance(text, str):
        return text
    text = re.sub(r'\[DEMO\]\s*', '', text)
    text = re.sub(r'^DEMO\s+(?=Unit\b)', '', text)
    return text.replace(' (Demo)', '').strip()


def is_seeded_statement(name, index, text):
    text = str(text or '')
    return text.startswith('[DEMO]') or (index < len(TEMPLATE) and text == TEMPLATE[index].format(n=name))


def plan_subject(d):
    sets, before = {}, {}
    name = d.get('subject_name') or ''
    cos = d.get('co') if isinstance(d.get('co'), list) else []
    new_cos, changed = [], False
    replacement = STATEMENTS.get(name)
    for i, c in enumerate(cos):
        c = dict(c)
        text = c.get('description')
        if is_seeded_statement(name, i, text):
            if replacement and i < len(replacement):
                c['description'] = replacement[i]
            else:
                c['description'] = strip_demo(text)
            changed = changed or c['description'] != text
        new_cos.append(c)
    if changed:
        sets['co'], before['co'] = new_cos, cos
    register = d.get('co_register') if isinstance(d.get('co_register'), dict) else None
    reg = dict(register or {})
    meta = [dict(m, topic=strip_demo(m.get('topic')), unit=strip_demo(m.get('unit'))) if isinstance(m, dict) else m for m in reg.get('metadata') or []]
    reg_changed = meta != (reg.get('metadata') or [])
    if reg_changed:
        reg['metadata'] = meta
    if d.get('demo_seed') and not reg.get('review_due'):
        reg.update(reviewed_on=REVIEWED_ON, review_due=REVIEW_DUE)
        reg_changed = True
    if reg_changed:
        sets['co_register'], before['co_register'] = reg, register
    for key in ('subject_name',):
        if isinstance(d.get(key), str) and d[key].endswith(' (Demo)'):
            sets[key], before[key] = d[key][:-len(' (Demo)')], d[key]
    if isinstance(d.get('subject_code'), str) and d['subject_code'].endswith('-DEMO'):
        sets['subject_code'], before['subject_code'] = d['subject_code'][:-len('-DEMO')], d['subject_code']
    return sets, before


def client():
    uri = settings.MONGODB_URI
    if 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    return AsyncIOMotorClient(uri, socketTimeoutMS=120000)[settings.DB_NAME]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup')
    parser.add_argument('--restore')
    args = parser.parse_args()
    db = client()
    if args.restore:
        rows = json_util.loads(open(args.restore, encoding='utf-8').read())
        for row in rows:
            unset = {k: '' for k, v in row['before'].items() if v is None}
            update = {'$set': {k: v for k, v in row['before'].items() if v is not None}}
            if unset:
                update['$unset'] = unset
            await db['subjectDetails'].update_one({'_id': row['_id']}, update)
        print('restored', len(rows))
        return
    institute = ObjectId(args.institute)
    docs = await db['subjectDetails'].find({'institute_id': institute, 'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}},
        {'subject_name': 1, 'subject_code': 1, 'co': 1, 'co_register': 1, 'demo_seed': 1}).to_list(None)
    changes = [(d['_id'], *plan_subject(d)) for d in docs]
    changes = [c for c in changes if c[1]]
    count = {}
    for _, sets, _ in changes:
        for k in sets:
            count[k] = count.get(k, 0) + 1
    print('apply' if args.apply else 'dry run', 'courses', len(changes), count)
    if not args.apply:
        return
    if not args.backup:
        raise SystemExit('--backup <file> is required with --apply')
    with open(args.backup, 'w', encoding='utf-8') as f:
        f.write(json_util.dumps([{'_id': i, 'before': b} for i, _, b in changes]))
    for _id, sets, _ in changes:
        await db['subjectDetails'].update_one({'_id': _id}, {'$set': sets})
    print('backup written to', args.backup)


if __name__ == '__main__':
    asyncio.run(main())
