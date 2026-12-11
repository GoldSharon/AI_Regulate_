import hashlib
from datetime import date
from pathlib import Path

from fastapi import HTTPException

import engine
from semantic_index import invalidate_publication
from observability import span, trace_input, trace_output
from store import ROOT, backend, transaction


COMPLIANCE = 'Compliance officer'
FIRST = 'Compliance review'
SECOND = 'Owner review'
REGULATORS = ('RBI', 'SEBI', 'IRDAI')


def require(value, status, message):
    if not value:
        raise HTTPException(status, message)
    return value


def citations_for(db, supplied, origin):
    require(isinstance(supplied, list) and 0 < len(supplied) <= 24, 422, 'Keep at least one verified clause, and no more than 24.')
    output = []
    for item in supplied:
        require(isinstance(item, dict), 422, 'Invalid citation.')
        source = db.get('source', item.get('source_id'))
        matches = [clause for clause in (source or {}).get('clauses', [])
                   if all(clause.get(key) == item.get(key) for key in ('clause', 'page', 'source_id'))
                   and item.get('quote') and item['quote'] in clause['quote']]
        require(matches, 422, 'Citation is not an exact passage from the stored source.')
        citation = {key: item[key] for key in ('source_id', 'clause', 'page', 'quote')}
        if citation not in output:
            output.append(citation)
    require(any(item['source_id'] == origin for item in output), 422, 'Retain evidence from the triggering circular.')
    return output


def insert_source(db, source, raw):
    digest = hashlib.sha256(raw).hexdigest()
    db.execute('INSERT INTO cw_documents(id,digest,content) VALUES(?,?,?)', (source['id'], digest, raw))
    record = {**source, 'digest': digest, 'ingested': False}
    db.put('source', record['id'], record, new=True)
    db.event(None, 'Source registered', 'Intake', record['title'], source_id=record['id'])
    return record


def initialize():
    with transaction(write=True) as db:
        db.init()
        if db.handbook():
            return
        seed = engine.seed_data()
        db.put('handbook', 1, {'version': 1, 'rules': seed['rules']}, new=True)
        for control in seed['controls']:
            db.put('control', control['id'], control, new=True)
        for index, entry in enumerate(seed['data_uses']):
            db.put('data_use', index, {**entry, 'rule_version': 1}, new=True)
        db.event(None, 'Handbook v1 loaded', 'Demo setup', 'Published the fictional baseline policy and control register.')
        for source in seed['sources']:
            raw = (ROOT / 'data' / 'circulars' / Path(source['filename']).name).read_bytes()
            source = insert_source(db, {**source, 'kind': 'Mock circular'}, raw)
            if source['regulator'] == 'RBI':
                analyze_source(db, source)


def analyze_source(db, source):
    if source['ingested']:
        return {'source_id': source['id'], 'already_ingested': True}
    handbook = db.handbook()
    rules = {item['id']: item for item in handbook['rules']}
    with span('circular.analyze', rule_count=len(rules)) as trace_id:
        try:
            controls = db.items('control')
            trace_input({'source_id': source['id'], 'mode': engine.analysis_mode(), 'clause_count': len(source.get('clauses', [])),
                         'rule_count': len(rules), 'control_count': len(controls)})
            drafts = engine.analyze(source, handbook['rules'], controls)
        except (ValueError, RuntimeError) as error:
            trace_output({'outcome': 'error'})
            raise HTTPException(502, 'Analysis failed; no partial findings were saved. Check the analysis configuration or try a demo PDF.') from error
        trace_output({'outcome': 'drafted', 'finding_count': len(drafts)})
    for index, draft in enumerate(drafts, 1):
        citations = citations_for(db, draft['citations'], source['id'])
        base = rules.get(draft['rule_id'], {})
        finding = {**draft, 'id': f"{source['id']}-F{index:02d}", 'regulator': source['regulator'],
                   'citations': citations, 'source_id': source['id'], 'status': FIRST, 'revision': 1,
                   'before': base.get('text', ''), 'base_version': base.get('version', 0), 'trace_id': trace_id}
        db.put('finding', finding['id'], finding, new=True)
        db.event(finding['id'], 'Finding drafted', 'Mapping agent', finding['title'], revision=1,
                 proposal=finding['proposal'], citations=citations, trace_id=trace_id)
    db.put('source', source['id'], {**source, 'ingested': True})
    db.event(None, 'Analysis finished', 'Mapping agent', f"{source['title']}: {len(drafts)} findings.", source_id=source['id'])
    return {'source_id': source['id'], 'count': len(drafts), 'already_ingested': False}


def ingest(source_id):
    with transaction(write=True) as db:
        return analyze_source(db, require(db.get('source', source_id), 404, 'Source not found.'))


def upload(raw, title, regulator, origin_url=None):
    digest = hashlib.sha256(raw).hexdigest()
    require(regulator in REGULATORS, 422, 'Choose RBI, SEBI, or IRDAI.')
    require(raw.startswith(b'%PDF-'), 422, 'Upload a searchable PDF document.')
    with transaction(write=True) as db:
        existing = db.execute('SELECT id FROM cw_documents WHERE digest=?', (digest,)).fetchone()
        if existing:
            source = db.get('source', existing[0])
            require(source['regulator'] == regulator, 409, 'This PDF already belongs to another regulator.')
        else:
            source_id = regulator + '-' + digest[:12]
            with span('circular.parse_pdf'):
                trace_input({'source_id': source_id, 'byte_count': len(raw), 'regulator': regulator})
                try:
                    clauses = engine.parse_pdf(raw, source_id)
                except ValueError as error:
                    trace_output({'outcome': 'error'})
                    raise HTTPException(422, 'Could not extract this PDF. Use a searchable, unencrypted PDF.') from error
                trace_output({'outcome': 'success' if clauses else 'empty', 'clause_count': len(clauses)})
                require(clauses, 422, 'No readable clauses found. Scanned PDFs require OCR before upload.')
            source = insert_source(db, {'id': source_id, 'title': title, 'regulator': regulator, 'filename': source_id + '.pdf',
                                        'clauses': clauses, 'kind': 'Imported PDF', 'origin_url': origin_url}, raw)
        return analyze_source(db, source)


def publish(db, finding, actor):
    handbook = db.handbook()
    rules = {rule['id']: rule for rule in handbook['rules']}
    existing = rules.get(finding['rule_id'], {})
    require(existing.get('version', 0) == finding['base_version'], 409,
            'The baseline changed. Edit the proposal against the current rule and repeat both approvals.')
    operation = finding['operation']
    require(operation in {'retain', 'retire', 'modify', 'create'}, 422, 'Unknown policy operation.')
    if operation in {'modify', 'retire'}:
        require(existing, 409, 'The referenced rule is no longer active.')
    if operation == 'create':
        require(not existing, 409, 'The proposed rule ID is already in use.')
    if operation != 'retain':
        new_version = handbook['version'] + 1
        if operation == 'retire':
            del rules[finding['rule_id']]
        else:
            rules[finding['rule_id']] = {**existing, 'id': finding['rule_id'], 'title': existing.get('title', finding['title']),
                                         'regulator': finding['regulator'], 'owner': finding['owner'], 'text': finding['proposal'],
                                         'version': new_version, 'category': finding['category'], 'subcategory': finding['subcategory'],
                                         'citations': finding['citations']}
        db.put('handbook', new_version, {'version': new_version, 'rules': list(rules.values())}, new=True)
        invalidate_publication(db, finding['rule_id'])
        db.event(finding['id'], f'Handbook v{new_version} published', actor, finding['proposal'], citations=finding['citations'])
    if finding['action'] and str(finding['gap']).lower() not in {'covered', 'fully covered'}:
        task_id = 'TASK-' + finding['id']
        db.put('task', task_id, {'id': task_id, 'finding_id': finding['id'], 'title': finding['action'], 'owner': finding['owner'],
                                 'deadline': finding['deadline'], 'due_date': finding.get('due_date'), 'status': 'Open'}, new=True)
        db.event(finding['id'], 'Owner task opened', actor, finding['action'], owner=finding['owner'])


def decide(finding_id, request):
    with span('review.decision'), transaction(write=True) as db:
        finding = require(db.get('finding', finding_id), 404, 'Finding not found.')
        require(finding['status'] in {FIRST, SECOND}, 409, 'This finding is already closed.')
        require(request.revision == finding['revision'], 409, 'A newer revision exists. Refresh before reviewing.')
        expected = COMPLIANCE if finding['status'] == FIRST else finding['reviewer']
        require(request.role == expected, 403, f'This step belongs to {expected}.')
        comment = request.comment.strip()
        require(comment, 422, 'Add a review note for the audit trail.')
        changed = {}
        if request.due_date is not None:
            require(request.decision == 'approve' and finding['status'] == FIRST, 422, 'Set the owner due date during compliance sign-off.')
            finding['due_date'] = changed['due_date'] = request.due_date.isoformat()
        if request.decision == 'edit':
            if request.proposal is not None:
                require(request.proposal.strip(), 422, 'Proposed wording cannot be blank.')
                changed['proposal'] = request.proposal.strip()
            if request.citations is not None:
                changed['citations'] = citations_for(db, [item.model_dump() for item in request.citations], finding['source_id'])
            require(changed, 422, 'Edit the wording or citations first.')
            active = next((rule for rule in db.handbook()['rules'] if rule['id'] == finding['rule_id']), {})
            if active.get('version', 0) != finding['base_version']:
                changed.update(base_version=active.get('version', 0), before=active.get('text', ''))
                if finding['operation'] == 'create' and active:
                    changed['operation'] = 'modify'
                elif finding['operation'] == 'modify' and not active:
                    changed['operation'] = 'create'
            if finding['operation'] == 'retain' and changed.get('proposal', finding['proposal']) != finding['proposal']:
                changed['operation'] = 'modify' if active else 'create'
            finding.update(changed, status=FIRST)
            event = 'Proposal edited; compliance review required'
        elif request.decision == 'reject':
            finding['status'] = 'Rejected'
            event = 'Proposal rejected'
        else:
            require(request.proposal is None and request.citations is None, 422, 'Save edits before approving.')
            require(finding['proposal'].strip(), 422, 'The source needs clarification. Edit the proposal with supported wording or reject it.')
            if finding['status'] == FIRST:
                finding['status'] = SECOND
                event = 'Compliance signed off'
            else:
                publish(db, finding, expected)
                finding['status'] = 'Published'
                event = 'Final approval recorded'
        finding['revision'] += 1
        db.put('finding', finding_id, finding)
        db.event(finding_id, event, expected, comment, revision=finding['revision'], changes=changed)
        return finding


def workspace(trace_enabled, analysis_mode):
    with transaction() as db:
        handbook = db.handbook()
        findings, sources = db.items('finding'), db.items('source')
        finding_scope = {row['id']: row['regulator'] for row in findings}
        source_scope = {row['id']: row['regulator'] for row in sources}
        monitor_scope = {row['id']: row['regulator'] for row in db.items('monitor')}
        audit = [{**entry, 'regulator': entry.get('regulator') or finding_scope.get(entry.get('finding_id'))
                  or source_scope.get(entry.get('source_id')) or monitor_scope.get(entry.get('monitor_id'))}
                 for entry in reversed(db.items('audit'))]
        tasks = [{**task, 'regulator': finding_scope.get(task['finding_id'])} for task in db.items('task')]
        return {'findings': findings, 'sources': sources, 'rules': handbook['rules'],
                'controls': db.items('control'), 'audit': audit, 'tasks': tasks,
                'handbook_version': handbook['version'], 'trace_enabled': trace_enabled, 'backend': backend(),
                'analysis_mode': analysis_mode, 'today': date.today().isoformat()}
