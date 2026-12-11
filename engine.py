"""Read-only circular analysis. Returned findings are drafts, never publication decisions."""

import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib import error, parse, request


ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
SKILL = ROOT / 'skills' / 'obligation-mapping' / 'SKILL.md'
MAX_BYTES = 12 * 1024 * 1024
MAX_PAGES = 120
MAX_TEXT = 1_000_000
NOT_STATED = 'Not stated'
CLARIFY = 'Needs clarification'
LOCATOR = re.compile(r'^\s*(?:(?:clause|section)\s+(\d+(?:\.\d+)*[a-z]?)\b|((?:\d+\.)+\d+[.)]?|\d+[.)])(?=\s|$))', re.I)
DUTY = re.compile(r'\b(must|shall|required to|may (?:only|not|use)|prohibited|no longer|should|is to be)\b', re.I)


def _json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _rows(name):
    with (DATA / name).open(encoding='utf-8', newline='') as stream:
        return list(csv.DictReader(stream))


def _catalog():
    return _json(DATA / 'circulars.json')


def _digests():
    return _json(DATA / 'circulars' / 'checksums.json')


def _citation(source_id, item):
    return {'source_id': source_id, **{key: item[key] for key in ('clause', 'page', 'quote')}}


def _pages(raw):
    if not isinstance(raw, bytes) or not raw.startswith(b'%PDF-') or len(raw) > MAX_BYTES:
        raise ValueError('Expected a searchable PDF of at most 12 MiB.')
    binary = shutil.which('pdftotext')
    if binary:
        try:
            result = subprocess.run([binary, '-layout', '-enc', 'UTF-8', '-eol', 'unix',
                                     '-l', str(MAX_PAGES + 1), '-', '-'], input=raw,
                                    capture_output=True, timeout=12, check=True)
        except (subprocess.SubprocessError, OSError) as exc:
            raise ValueError('PDF extraction failed. Check for encryption, corruption or excessive size.') from exc
        if len(result.stdout) > MAX_TEXT * 4:
            raise ValueError('PDF text exceeds the extraction limit.')
        pages = result.stdout.decode('utf-8').split('\f')
        if pages and not pages[-1].strip():
            pages.pop()
    else:
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise RuntimeError('Install Poppler (pdftotext) or pypdf to extract PDFs.') from exc
        try:
            reader = PdfReader(io.BytesIO(raw), strict=False)
            if reader.is_encrypted or len(reader.pages) > MAX_PAGES:
                raise ValueError('Encrypted or oversized PDF.')
            pages = [page.extract_text() or '' for page in reader.pages]
        except Exception as exc:
            raise ValueError('PDF extraction failed. Check encryption, size and file integrity.') from exc
    if len(pages) > MAX_PAGES or sum(map(len, pages)) > MAX_TEXT:
        raise ValueError(f'PDF exceeds {MAX_PAGES} pages or the extracted text limit.')
    if not pages or any(not page.strip() for page in pages):
        raise ValueError('At least one page has no searchable text. Supply a text-layer PDF or review it manually.')
    return pages


def _excerpts(pages, source_id):
    excerpts = []
    for number, page in enumerate(pages, 1):
        pending_label = None
        sequence = 0
        for paragraph in re.split(r'\n[ \t]*\n+', page):
            lines = paragraph.splitlines(keepends=True)
            starts = [index for index, line in enumerate(lines) if LOCATOR.match(line)]
            boundaries = sorted({0, *starts, len(lines)})
            for start, end in zip(boundaries, boundaries[1:]):
                passage = ''.join(lines[start:end]).strip()
                if not passage:
                    continue
                marker = LOCATOR.match(passage)
                if marker:
                    pending_label = (marker[1] or marker[2]).rstrip('.)')
                    passage = passage[marker.end():].lstrip(' .:)\t\n')
                    if not passage:
                        continue
                sequence += 1
                excerpts.append({'source_id': source_id, 'clause': pending_label or f'p{number}-excerpt-{sequence}',
                                 'page': number, 'quote': passage})
                pending_label = None
    return excerpts


def parse_pdf(raw: bytes, source_id: str) -> list:
    """Extract exact page-local text. Synthetic excerpt labels are not official clause numbers."""
    if not isinstance(source_id, str) or not source_id.strip():
        raise ValueError('Provide a nonempty source ID.')
    pages = _pages(raw)
    digest = hashlib.sha256(raw).hexdigest()
    fixture_id = next((key for key, value in _digests().items() if value == digest), None)
    if not fixture_id:
        clauses = _excerpts(pages, source_id)
        if not clauses:
            raise ValueError('No citable text was found. Review the PDF manually.')
        return clauses
    fixture = next(item for item in _catalog() if item['id'] == fixture_id)
    for item in fixture['clauses']:
        locator = re.escape('Clause ' + item['clause'])
        if not re.search(locator + r'\s+' + re.escape(item['quote']), pages[item['page'] - 1]):
            raise ValueError('Fixture locator or exact quote does not match its PDF. Rebuild the fixture.')
    return [_citation(source_id, item) for item in fixture['clauses']]


def seed_data() -> dict:
    """Load fresh, mutable records. Always verify the seed citations against the actual PDFs."""
    rules = [{**row, 'version': int(row['version']), 'citations': []} for row in _rows('handbook.csv')]
    sources = []
    digests = _digests()
    for item in _catalog():
        raw = (DATA / 'circulars' / item['filename']).read_bytes()
        if digests[item['id']] != hashlib.sha256(raw).hexdigest():
            raise ValueError('Fictional PDF changed without updating its fixture checksum.')
        sources.append({'id': item['id'], 'title': 'Fictional circular: ' + item['title'],
                        'regulator': item['regulator'], 'filename': item['filename'],
                        'clauses': parse_pdf(raw, item['id'])})
    return {'sources': sources, 'rules': rules, 'controls': _rows('controls.csv'), 'data_uses': _rows('data_uses.csv')}


def _unique_id(source, citation, rules):
    parts = [source['id'], citation['page'], citation['clause'], citation['quote']]
    digest = hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:20]
    base = 'DRAFT-' + digest
    existing = {rule['id'] for rule in rules}
    proposed = base
    suffix = 1
    while proposed in existing:
        suffix += 1
        proposed = f'{base}-{suffix}'
    return proposed


def _reviewer(category):
    return 'Security officer' if category in {'Data governance', 'Information security'} else 'Operations officer'


def _draft(source, citation, rules, rule=None):
    category = rule['category'] if rule else 'Unmapped'
    return {'title': 'Review source applicability', 'rule_id': rule['id'] if rule else _unique_id(source, citation, rules),
            'category': category, 'subcategory': rule['subcategory'] if rule else 'Officer triage',
            'categories': [category], 'owner': rule['owner'] if rule else 'Compliance review',
            'reviewer': _reviewer(category), 'actor': NOT_STATED, 'deadline': NOT_STATED,
            'gap': CLARIFY, 'severity': 'low', 'confidence': 0.2,
            'reason': 'Applicability, mapping and control coverage have not been established from the supplied material.',
            'before': rule['text'] if rule else '', 'proposal': '',
            'action': 'Verify the source, scope and supporting evidence before drafting any policy change.',
            'operation': 'retain' if rule else 'create', 'citations': [dict(citation)]}


def _control_state(rule_id, supplied, baseline, expected):
    actual = [item for item in supplied if item.get('rule_id') == rule_id]
    reference = [item for item in baseline if item['rule_id'] == rule_id]
    def signature(item):
        return tuple(item.get(key, '') for key in ('id', 'system', 'evidence', 'owner'))
    if not actual or not reference or sorted(map(signature, actual)) != sorted(map(signature, reference)):
        return 'unknown', 'No verified fixture control evidence matches the current register for this rule.'
    return expected, ' '.join(f"{item['id']} ({item['system']}): {item['evidence']}" for item in actual)


def _fixture_finding(source, spec, citation, rules, controls, baseline, control_baseline, known_wording):
    rule_id = spec['rule_id']
    rule = next((row for row in rules if row['id'] == rule_id), None)
    intent = spec.get('intent', 'align')
    if intent == 'create' and rule is None:
        rule = next((row for row in rules if row['regulator'] == source['regulator'] and row['text'] == spec['quote']), None)
    draft = _draft(source, citation, rules, rule)
    if rule and rule['regulator'] != source['regulator']:
        return _draft(source, citation, rules)
    base = baseline.get(rule_id, {})
    category = spec['categories'][0]
    draft.update(title=spec['title'], category=category, categories=list(spec['categories']),
                 subcategory=spec.get('subcategory', base.get('subcategory')), reviewer=_reviewer(category),
                 actor=spec['actor'], deadline=spec.get('deadline', NOT_STATED),
                 owner=(rule or spec).get('owner', 'Compliance review'))
    quote = citation['quote']
    if rule is None:
        current = {row['id']: row['text'] for row in rules if row['regulator'] == source['regulator']}
        expected = {key: row['text'] for key, row in baseline.items() if row['regulator'] == source['regulator']}
        familiar = current.keys() == expected.keys() and all(
            text in {expected[key], known_wording.get(key)} for key, text in current.items())
        if intent == 'create' and familiar:
            draft.update(rule_id=rule_id, proposal=quote, gap='Missing rule', severity='medium', confidence=0.90,
                         reason='Fictional scenario: no corresponding tracking requirement appears in the supplied baseline handbook. This is not evidence of an operational failure.',
                         action=spec['action'])
        else:
            draft.update(reason='Fictional scenario: the expected handbook context is absent or has changed. Inspect the register for an existing requirement before proposing a replacement.')
        return draft
    if rule['text'] not in {base.get('text'), quote}:
        draft.update(reason='Fictional scenario: the mapped rule has different wording from the reviewed baseline. An officer must compare the current version; no change was drafted.')
        return draft
    state, evidence = _control_state(rule['id'], controls, control_baseline, spec['control'])
    if intent == 'retire' and rule['text'] == base.get('text'):
        draft.update(operation='retire', proposal=quote, gap='Withdrawn requirement', severity='medium', confidence=0.95,
                     reason='Fictional scenario: the cited stop instruction targets exactly the separate digest required by this rule. Ordinary trade confirmations remain in scope. ' + evidence,
                     action=spec['action'])
    elif rule['text'] != quote:
        draft.update(operation='modify', proposal=quote, gap='Policy and control gap' if state == 'conflict' else 'Policy gap',
                     severity='high' if state == 'conflict' else 'medium', confidence=0.95 if state == 'conflict' else 0.82,
                     reason=f"Fictional scenario: {rule['id']} still uses the earlier timing or trigger instead of the cited requirement. {evidence}",
                     action=spec['action'] if state == 'conflict' else 'Review the changed policy timing and verify the current control configuration.')
    elif state == 'supports':
        draft.update(proposal=rule['text'], gap='Covered', severity='low', confidence=0.96, action='',
                     reason=f"Fictional scenario: the current rule has the cited wording and the supplied control register documents its scope. {evidence} This is documented coverage, not a test of operation.")
    elif state == 'conflict':
        draft.update(proposal=rule['text'], gap='Control gap', severity='high', confidence=0.94,
                     reason='Fictional scenario: policy already matches; the documented system setting does not. ' + evidence,
                     action=spec['action'])
    else:
        draft.update(proposal=rule['text'], confidence=0.43,
                     reason='Fictional scenario: policy wording matches; operation remains unverified. ' + evidence,
                     action=spec.get('action', 'Request current control evidence from the owner.'))
    return draft


def _source_overlap(left, right):
    ignored = {'with', 'within', 'without', 'must', 'shall', 'should', 'required', 'only', 'from', 'that',
               'this', 'than', 'then', 'days', 'business', 'hours', 'when', 'after', 'before', 'operations'}
    def words(text):
        if modal := DUTY.search(text):
            text = text[modal.end():]
        return set(re.findall(r'[a-z]{4,}', text.lower())) - ignored
    return words(left) & words(right)


def _apply_live_draft(draft, candidate, citation, full_quote, rule, scoped):
    """Only draft a bounded, verbatim obligation; uncertainty must not become policy wording."""
    plan = candidate.get('draft')
    quote = citation['quote']
    duty = DUTY.search(quote)
    actor = candidate.get('actor')
    if (not isinstance(plan, dict) or plan.get('scope') != 'self-contained' or plan.get('proposal') != quote
            or quote != full_quote or not duty or not actor or not candidate['categories'] or not scoped
            or actor not in quote[:duty.start()] or len(quote) > 1200 or len(DUTY.findall(quote)) != 1
            or (not candidate.get('deadline') and re.search(r'\b(within|no later than|by the|before|annually|monthly|weekly|daily)\b', quote, re.I))
            or re.search(r'\b(subject to|unless|except|as defined|as specified|referred to|see (?:section|clause|annex)|under (?:section|clause|annex))\b', quote, re.I)):
        return
    control = candidate.get('control_id')
    operation, basis = plan.get('operation'), plan.get('basis')
    if (operation, basis) == ('modify', 'policy discrepancy'):
        if (not rule or candidate['assessment'] != 'potential discrepancy' or quote == rule['text']
                or candidate.get('rule_quote') != rule['text'] or len(_source_overlap(quote, rule['text'])) < 2
                or len(DUTY.findall(rule['text'])) != 1 or re.search(r'[.!?]\s+\S|;', rule['text'])):
            return
        draft.update(operation='modify', gap='Potential policy gap', severity='medium', confidence=0.62,
                     proposal=quote, action=f"Compare the proposed wording against {rule['id']} and verify "
                     + (f'{control} before changing its configuration.' if control else 'the corresponding control with its owner.'),
                     reason=f"Live draft for officer review: compare the full cited duty with {rule['id']}: {rule['text']} "
                            'The model suggests a policy discrepancy; applicability and execution are not established.')
    elif (operation, basis) == ('create', 'no matching rule'):
        checked = plan.get('checked_rule_ids')
        if (rule or candidate['assessment'] != 'insufficient evidence' or not isinstance(checked, list)
                or not all(isinstance(key, str) for key in checked) or set(checked) != {row['id'] for row in scoped}
                or any(' '.join(row['text'].casefold().split()) == ' '.join(quote.casefold().split()) for row in scoped)):
            return
        owners = {row['owner'] for row in scoped if row['category'] == draft['category']}
        draft.update(operation='create', gap='Possible missing rule', severity='medium', confidence=0.50,
                     proposal=quote, subcategory='Proposed rule', owner=owners.pop() if len(owners) == 1 else 'Compliance review',
                     reason=f'Live draft for officer review: no corresponding rule was identified among the {len(scoped)} supplied in-scope rules. '
                            'The register may be incomplete; confirm scope and search for equivalent wording before creating anything.',
                     action='Check for an equivalent active rule, confirm the proposed category and owner, and identify the supporting control.')
    elif (operation, basis) == ('retain', 'control discrepancy'):
        if (not rule or candidate['assessment'] != 'potential discrepancy' or quote != rule['text']
                or candidate.get('rule_quote') != rule['text'] or not control):
            return
        draft.update(operation='retain', gap='Potential control gap', severity='medium', confidence=0.61,
                     proposal=rule['text'], reason=f"Live draft for officer review: {rule['id']} already has the cited wording. "
                     'The linked register entry may differ; actual system behavior has not been tested.',
                     action=f'Have the control owner verify {control} against the cited duty and provide dated evidence; preserve the existing rule.')


def _scope_review(source, citation, rules, candidate=None, full_quote=None):
    scoped = [row for row in rules if row['regulator'] == source.get('regulator')]
    exact = [row for row in scoped if row['text'] == citation['quote']]
    rule = exact[0] if len(exact) == 1 else None
    if candidate and candidate.get('rule_id'):
        rule = next((row for row in scoped if row['id'] == candidate['rule_id']), rule)
    draft = _draft(source, citation, rules, rule)
    draft.update(actor='Not verified', deadline='Not verified')
    if match := DUTY.search(citation['quote']):
        actor = citation['quote'][:match.start()].strip()
        if re.fullmatch(r'[\w ,&-]{2,65}', actor):
            draft['actor'] = actor
        draft['title'] = 'Review potential obligation: ' + ' '.join(citation['quote'].split())[:74].rstrip()
    if rule:
        draft['reason'] = f"Candidate mapping to {rule['id']}; document applicability and operation of its controls are unverified. No policy change has been drafted."
    if candidate:
        draft.update(actor=candidate.get('actor') or draft['actor'], deadline=candidate.get('deadline') or 'Not verified')
        if candidate['categories']:
            draft['categories'] = list(dict.fromkeys(([rule['category']] if rule else []) + candidate['categories']))
            draft['category'] = draft['categories'][0]
            draft['reviewer'] = _reviewer(draft['category'])
        draft['reason'] += ' Live model hypothesis (not a finding of compliance): ' + candidate['assessment'] + '.'
        draft['confidence'] = 0.35 if rule else 0.25
        if full_quote is not None:
            _apply_live_draft(draft, candidate, citation, full_quote, rule, scoped)
        if candidate.get('control_id'):
            draft['reason'] += f" Compare {candidate['control_id']}: {candidate['control_quote']}"
    return draft


def analysis_mode():
    return 'live' if os.getenv('CLAUSEWORK_LIVE_LLM') == '1' else 'offline'


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _live_candidates(source, clauses, rules, controls):
    from observability import model_request, model_response, span, trace_input, trace_output

    endpoint = os.getenv('CLAUSEWORK_LLM_URL', '').strip()
    model = os.getenv('CLAUSEWORK_LLM_MODEL', '').strip()
    url = parse.urlsplit(endpoint)
    local = url.hostname in {'localhost', '127.0.0.1', '::1'}
    if not model or not url.hostname or url.username or url.password or url.query or url.fragment or not (
            url.scheme == 'https' or (local and url.scheme == 'http')):
        raise ValueError('Live mode requires CLAUSEWORK_LLM_MODEL and a full HTTPS CLAUSEWORK_LLM_URL (HTTP only on loopback).')
    scoped = [row for row in rules if row['regulator'] == source.get('regulator')]
    rule_ids = {row['id'] for row in scoped}
    relevant = [row for row in controls if row.get('rule_id') in rule_ids]
    payload = json.dumps({'regulator_label': source.get('regulator'),
                          'clauses': [{'index': index, 'text': row['quote']} for index, row in enumerate(clauses)],
                          'rules': [{key: row[key] for key in ('id', 'text', 'category', 'subcategory')} for row in scoped],
                          'controls': [{key: row[key] for key in ('id', 'rule_id', 'evidence')} for row in relevant]}, ensure_ascii=False)
    if len(payload.encode()) > 100_000:
        raise ValueError('Document/register is too large for this live review. Use offline mode or a smaller source.')
    body = json.dumps({'model': model, 'messages': [{'role': 'system', 'content': SKILL.read_text(encoding='utf-8')},
                                                    {'role': 'user', 'content': payload}]}).encode()
    headers = {'Content-Type': 'application/json'}
    if key := os.getenv('CLAUSEWORK_LLM_API_KEY'):
        headers['Authorization'] = 'Bearer ' + key
    with span('circular.map'):
        trace_input({'source_id': source['id'], 'clause_count': len(clauses), 'rule_count': len(scoped), 'control_count': len(relevant)})
        azure = url.hostname.endswith(('.openai.azure.com', '.services.ai.azure.com'))
        model_request(model, provider='azure.ai.openai' if azure else 'openai-compatible')
        try:
            with request.build_opener(_NoRedirect()).open(request.Request(endpoint, data=body, headers=headers), timeout=20) as result:
                response = result.read(1_000_001)
            if len(response) > 1_000_000:
                raise ValueError('Oversized response.')
            response_dict = json.loads(response)
            if not isinstance(response_dict, dict):
                raise ValueError('Expected a response object.')
            model_response(response_dict)
            candidates = json.loads(response_dict['choices'][0]['message']['content'])['candidates']
            if not isinstance(candidates, list):
                raise ValueError('Expected a list of candidates.')
        except (error.URLError, OSError, KeyError, IndexError, TypeError, ValueError) as exc:
            trace_output({'outcome': 'provider_error' if isinstance(exc, OSError) else 'invalid_response'})
            raise ValueError('Live analysis failed or returned invalid JSON. No model changes were applied; retry or select offline mode.') from exc
        trace_output({'outcome': 'success', 'candidate_count': len(candidates)})
    by_id = {row['id']: row for row in scoped}
    taxonomy = {row['category'] for row in scoped} | {'Customer protection', 'Data governance', 'Information security', 'Payments', 'Market operations', 'Claims'}
    accepted, seen = {}, {}
    for item in candidates:
        if not isinstance(item, dict) or type(index := item.get('index')) is not int or not 0 <= index < len(clauses):
            continue
        quote = item.get('quote')
        if not isinstance(quote, str) or not quote.strip() or quote not in clauses[index]['quote']:
            continue
        if any(value and (not isinstance(value, str) or value not in quote) for value in (item.get('actor'), item.get('deadline'))):
            continue
        assessment = item.get('assessment')
        if assessment not in ('potential match', 'potential discrepancy', 'insufficient evidence'):
            continue
        categories = item.get('categories', [])
        if not isinstance(categories, list) or any(not isinstance(tag, str) or tag not in taxonomy for tag in categories):
            continue
        rule_id = item.get('rule_id')
        if any(value is not None and not isinstance(value, str) for value in
               (rule_id, item.get('control_id'), item.get('actor'), item.get('deadline'))):
            continue
        if rule_id and (not isinstance(rule_id, str) or rule_id not in by_id or not isinstance(item.get('rule_quote'), str)
                        or not item['rule_quote'].strip() or item['rule_quote'] not in by_id[rule_id]['text']):
            continue
        control_id = item.get('control_id')
        if control_id and not any(row['id'] == control_id and row['rule_id'] == rule_id and isinstance(item.get('control_quote'), str)
                                  and item['control_quote'].strip() and item['control_quote'] in row['evidence'] for row in relevant):
            continue
        if assessment != 'insufficient evidence' and not rule_id:
            continue
        identity = (index, quote, rule_id or '')
        if identity in seen:
            if seen[identity].get('draft') != item.get('draft') or seen[identity]['assessment'] != assessment:
                seen[identity].update(draft=None, assessment='insufficient evidence')
            continue
        seen[identity] = {**item, 'categories': categories}
        accepted.setdefault(index, []).append(seen[identity])
    return accepted


def analyze(source: dict, rules: list, controls: list) -> list:
    """Compare to the supplied current register. No writes, network or model calls by default."""
    clauses, seen = [], set()
    for item in source.get('clauses', []):
        if (item.get('source_id') != source['id'] or type(item.get('page')) is not int or item['page'] < 1
                or not isinstance(item.get('clause'), str) or not item['clause'].strip()
                or not isinstance(item.get('quote'), str) or not item['quote'].strip()):
            raise ValueError('Clause has an invalid source, page, locator or quote.')
        identity = (item['page'], item['clause'], item['quote'])
        if identity not in seen:
            seen.add(identity)
            clauses.append(_citation(source['id'], item))
    if not clauses:
        return []
    live = _live_candidates(source, clauses, rules, controls) if analysis_mode() == 'live' else {}
    digests = _digests()
    for fixture in _catalog():
        if (source['id'] == fixture['id'] and source.get('regulator') == fixture['regulator']
                and source.get('digest', digests[fixture['id']]) == digests[fixture['id']]
                and clauses == [_citation(fixture['id'], spec) for spec in fixture['clauses']]):
            baseline = {row['id']: row for row in _rows('handbook.csv')}
            control_baseline = _rows('controls.csv')
            known_wording = {spec['rule_id']: spec['quote'] for spec in fixture['clauses']}
            result = []
            for index, (spec, citation) in enumerate(zip(fixture['clauses'], clauses)):
                finding = _fixture_finding(source, spec, citation, rules, controls, baseline, control_baseline, known_wording)
                if live.get(index):
                    finding['reason'] += ' Live model hypothesis (not controlling): ' + live[index][0]['assessment'] + '.'
                result.append(finding)
            return result
    result = []
    for index, citation in enumerate(clauses):
        if live.get(index):
            for candidate in live[index]:
                result.append(_scope_review(source, {**citation, 'quote': candidate['quote']}, rules, candidate,
                                            citation['quote'] if len(live[index]) == 1 else None))
        elif DUTY.search(citation['quote']):
            result.append(_scope_review(source, citation, rules))
    return result or [_scope_review(source, clauses[0], rules)]
