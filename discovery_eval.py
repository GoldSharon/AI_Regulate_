"""Independent, metadata-only reference evaluator for the fictional discovery database."""

from collections import defaultdict


METRIC_NAME = 'Discovery · Flagging Faithfulness v1'

REFERENCE = {
    ('RBI', 'customer_profiles', 'customer_id', 'TEXT'): 'Personal identifier',
    ('RBI', 'customer_profiles', 'email', 'TEXT'): 'Contact',
    ('RBI', 'customer_profiles', 'contact_list', 'TEXT'): 'Contact',
    ('RBI', 'customer_profiles', 'biometric_template', 'BLOB'): 'Biometric',
    ('SEBI', 'broker_alerts', 'account_ref', 'TEXT'): 'Financial',
    ('SEBI', 'broker_alerts', 'email', 'TEXT'): 'Contact',
    ('SEBI', 'broker_alerts', 'tax_identifier', 'TEXT'): 'Government ID',
    ('SEBI', 'broker_alerts', 'campaign_code', 'TEXT'): None,
    ('IRDAI', 'claim_intake', 'policy_number', 'TEXT'): 'Personal identifier',
    ('IRDAI', 'claim_intake', 'diagnosis_notes', 'TEXT'): 'Health',
    ('IRDAI', 'claim_intake', 'beneficiary_phone', 'TEXT'): 'Contact',
}


def evaluate_flags(catalog, predictions, purposes, entries, rules):
    """Grade raised flags, separately counting missed flags and unlabelled columns."""
    handbook = {rule['id']: (rule['regulator'], rule['version']) for rule in rules}
    uses = defaultdict(set)
    stale_uses = defaultdict(set)
    for entry in entries:
        if entry.get('status', 'approved') not in ('approved', 'published', 'active'):
            continue
        if any(entry.get(key, True) is not True for key in ('published', 'approved', 'is_current')):
            continue
        owner, current_version = handbook.get(entry['rule_id'], (None, None))
        regulator = entry.get('regulator', owner)
        if not regulator or (owner is not None and owner != regulator):
            continue
        key = (regulator, entry['table'], entry['field'])
        citation = (entry['purpose'], entry['rule_id'], entry.get('rule_version', 1))
        if owner is not None and current_version == citation[2]:
            uses[key].add(citation)
        else:
            stale_uses[key].add((*citation, current_version, entry.get('policy_text')))

    expected = {}
    observed = {column[:3] for column in catalog}
    for column in catalog:
        if column not in REFERENCE:
            continue
        key = column[:3]
        declared = purposes.get(key)
        purpose = declared if declared and declared.strip() else None
        evidence = uses[key]
        stale = stale_uses[key]
        matches = {rule_id for registered, rule_id, version in evidence if purpose and registered == purpose}
        if matches:
            coverage = 'Allowed'
        elif not evidence and not stale:
            coverage = 'Extra field'
        elif purpose is None:
            coverage = 'Unknown purpose'
        elif any(citation[0] == purpose for citation in stale):
            coverage = 'Stale policy'
        else:
            coverage = 'Wrong purpose'
        expected[key] = (coverage, REFERENCE[column], purpose, evidence, stale, matches)

    supported = unsupported = ungraded = 0
    seen = set()
    raised = set()
    for row in predictions:
        if row['status'] != 'flagged':
            continue
        key = (row['regulator'], row['table'], row['field'])
        if key not in observed or key in seen:
            unsupported += 1
            continue
        seen.add(key)
        if key not in expected:
            ungraded += 1
            continue
        raised.add(key)
        coverage, sensitivity, purpose, evidence, stale, matches = expected[key]
        citations = {(use['purpose'], use['rule_id'], use['version']) for use in row['allowed_uses']}
        stale_citations = {(use['purpose'], use['rule_id'], use['version'], use['current_version'], use.get('text'))
                           for use in row.get('stale_uses', [])}
        if ((coverage != 'Allowed' or sensitivity is not None) and row['coverage'] == coverage
                and row['sensitivity'] == sensitivity and row['purpose'] == purpose and citations == evidence and stale_citations == stale
                and (row['rule_id'] in matches if matches else row['rule_id'] is None)):
            supported += 1
        else:
            unsupported += 1

    expected_flags = {key for key, (coverage, sensitivity, *_) in expected.items() if coverage != 'Allowed' or sensitivity is not None}
    graded = supported + unsupported
    return {'name': METRIC_NAME, 'score': supported / graded if graded else None,
            'supported_flags': supported, 'graded_flags': graded, 'unsupported_flags': unsupported,
            'ungraded_flags': ungraded, 'expected_flags': len(expected_flags), 'missed_flags': len(expected_flags - raised),
            'reference_fields': len(expected), 'inspected_fields': len(observed)}
