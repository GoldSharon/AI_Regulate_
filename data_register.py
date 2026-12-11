"""Versioned permissions in the demo workspace. Nothing here changes the inspected database."""

import os
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

import discovery_agent
import handbook_chat
import register_interpreter
from store import transaction
from workflow import COMPLIANCE, REGULATORS, require


router = APIRouter(prefix='/api/data-register')
Regulator = Literal['RBI', 'SEBI', 'IRDAI']
IDENTIFIER = r'^[a-z][a-z0-9_]{0,62}$'


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Entry(Input):
    table: str = Field(pattern=IDENTIFIER)
    field: str = Field(pattern=IDENTIFIER)
    purpose: str = Field(min_length=1, max_length=200)
    owner: str = Field(min_length=1, max_length=160)
    rule_id: str = Field(min_length=1, max_length=128)
    rule_version: int = Field(ge=1, strict=True)


class Draft(Input):
    role: str = Field(max_length=160)
    description: str = Field(min_length=5, max_length=2000)
    operation: Literal['add', 'modify', 'remove']
    target_id: str | None = Field(default=None, max_length=120)
    base_version: int = Field(ge=1, strict=True)


class Decision(Input):
    role: str = Field(max_length=160)
    decision: Literal['approve', 'reject']
    entry: Entry | None = None
    comment: str = Field(min_length=1, max_length=1000)


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def save_snapshot(db, regulator, version, entries, actor, proposal_id=None):
    db.put('register_snapshot', f'{regulator}:{version}', {'regulator': regulator, 'version': version,
           'entries': entries, 'published_at': now(), 'published_by': actor, 'proposal_id': proposal_id}, new=True)
    db.put('register_head', regulator, {'version': version})


def evidence(rule):
    return {'policy_text': rule['text'], 'policy_title': rule['title'], 'citations': rule.get('citations', [])}


def initialize():
    with transaction(write=True) as db:
        for regulator in REGULATORS:
            if db.get('register_head', regulator):
                continue
            baseline = {rule['id']: rule for rule in db.get('handbook', 1)['rules'] if rule['regulator'] == regulator}
            entries = []
            for item in db.items('data_use'):
                rule = baseline.get(item['rule_id'])
                if not rule or rule['version'] != item.get('rule_version', 1):
                    continue
                entries.append({**item, 'id': uuid4().hex, 'regulator': regulator, 'owner': rule['owner'],
                                'rule_version': rule['version'], **evidence(rule)})
            save_snapshot(db, regulator, 1, entries, 'Demo setup')


def current_version(db, regulator):
    return db.get('register_head', regulator)['version']


def snapshot(db, regulator, version):
    return require(db.get('register_snapshot', f'{regulator}:{version}'), 404, 'Register version not found.')


def scan_register(db, regulator=None):
    versions = {scope: current_version(db, scope) for scope in ([regulator] if regulator else REGULATORS)}
    return versions, [item for scope, version in versions.items() for item in snapshot(db, scope, version)['entries']]


def scoped_rules(db, regulator):
    return [rule for rule in db.handbook()['rules'] if rule['regulator'] == regulator]


def scoped_tables(regulator):
    tables, fields = discovery_agent.demo_inventory(regulator)
    by_table = {table['name']: [] for table in tables}
    for field in fields:
        by_table[field['table']].append(field['field'])
    return [{'name': name, 'fields': columns} for name, columns in by_table.items()]


@router.get('/{regulator}')
def read_register(regulator: Regulator, version: int | None = Query(default=None, ge=1)):
    with transaction() as db:
        head = current_version(db, regulator)
        edition = snapshot(db, regulator, version or head)
        rules = scoped_rules(db, regulator)
        pins = {(rule['id'], rule['version']) for rule in rules}
        proposals = [row for row in db.items('register_proposal') if row['regulator'] == regulator] if edition['version'] == head else []
        return {**edition, 'current_version': head, 'versions': list(range(head, 0, -1)),
                'entries': [{**row, 'policy_current': (row['rule_id'], row['rule_version']) in pins} for row in edition['entries']],
                'rules': rules, 'proposals': sorted(proposals, key=lambda row: row['created_at'], reverse=True),
                'live_available': os.getenv('CLAUSEWORK_LIVE_LLM') == '1'}


def pinned(entry, rules, tables):
    require(any(row['name'] == entry.table for row in tables), 422, 'Choose a table in this regulator’s discovery database.')
    rule = next((row for row in rules if row['id'] == entry.rule_id and row['version'] == entry.rule_version), None)
    require(rule, 409, 'The supporting policy or version is not current in this workspace. Refresh and review it again.')
    return {**entry.model_dump(), **evidence(rule)}


def check_change(operation, new_entry, target, entries):
    if operation == 'modify':
        require(any(new_entry[key] != target.get(key) for key in Entry.model_fields), 422,
                'This proposal does not change the registered use. Describe a change or reject the draft.')
    def identity(row):
        return (row['table'], row['field'], row['purpose'].casefold())
    require(not any(row['id'] != (target or {}).get('id') and identity(row) == identity(new_entry) for row in entries),
            409, 'This table, column and purpose are already registered. Select that use to modify or remove it.')


def require_base(db, regulator, version):
    require(current_version(db, regulator) == version, 409,
            'A newer register was published. Refresh and create a new proposal against it.')
    return snapshot(db, regulator, version)['entries']


@router.post('/{regulator}/proposals', status_code=201)
def propose(regulator: Regulator, request: Draft):
    require(request.role == COMPLIANCE, 403, 'Switch to the compliance officer demo persona to propose data uses.')
    require((request.operation == 'add') == (request.target_id is None), 422, 'Select one existing use for a change or removal, and no target for an addition.')
    with transaction() as db:
        entries = require_base(db, regulator, request.base_version)
        rules = scoped_rules(db, regulator)
    target = next((row for row in entries if row['id'] == request.target_id), None)
    require(request.operation == 'add' or target, 404, 'The selected use is not in this regulator’s register.')
    model, entry = None, target
    if request.operation != 'remove':
        tables = scoped_tables(regulator)
        try:
            suggestion, model = register_interpreter.interpret(request.description, request.operation, target, rules, entries, tables)
        except handbook_chat.ChatUnavailable as error:
            raise HTTPException(503, 'Live interpretation is unavailable. Check the configured model and try again.') from error
        except handbook_chat.InvalidAnswer as error:
            raise HTTPException(502, 'The model did not return a verifiable draft. No changes were saved.') from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        try:
            entry_input = Entry.model_validate({key: suggestion.get(key) for key in Entry.model_fields})
        except ValueError as error:
            raise HTTPException(502, 'The model returned invalid register fields. No changes were saved.') from error
    with transaction(write=True) as db:
        entries = require_base(db, regulator, request.base_version)
        if request.operation != 'remove':
            entry = pinned(entry_input, scoped_rules(db, regulator), tables)
            check_change(request.operation, entry, target, entries)
        draft = {'id': uuid4().hex, 'regulator': regulator, 'base_version': request.base_version, 'operation': request.operation,
                 'target_id': request.target_id, 'before': target, 'entry': entry, 'description': request.description,
                 'status': 'Pending', 'model': model, 'created_at': now(), 'created_by': request.role}
        db.put('register_proposal', draft['id'], draft, new=True)
        db.event(None, 'Data use proposed', request.role, request.description, regulator=regulator, proposal_id=draft['id'])
    return draft


@router.post('/{regulator}/proposals/{proposal_id}/decision')
def decide(regulator: Regulator, proposal_id: str, request: Decision):
    require(request.role == COMPLIANCE, 403, 'Only the compliance officer demo persona can decide this proposal.')
    with transaction(write=True) as db:
        draft = db.get('register_proposal', proposal_id)
        require(draft and draft['regulator'] == regulator, 404, 'Proposal not found in this workspace.')
        require(draft['status'] == 'Pending', 409, 'This proposal has already been decided.')
        if request.decision == 'approve':
            entries = require_base(db, regulator, draft['base_version'])
            target = draft['before']
            if draft['operation'] == 'remove':
                require(request.entry is None, 422, 'A removal cannot contain a replacement entry.')
                updated = [row for row in entries if row['id'] != target['id']]
            else:
                original = {key: draft['entry'][key] for key in Entry.model_fields}
                signed = request.entry or Entry(**original)
                entry = pinned(signed, scoped_rules(db, regulator), scoped_tables(regulator))
                check_change(draft['operation'], entry, target, entries)
                published = {**entry, 'id': target['id'] if target else uuid4().hex, 'regulator': regulator}
                updated = [published if target and row['id'] == target['id'] else row for row in entries]
                if not target:
                    updated.append(published)
                draft['approved_entry'] = published
            version = draft['base_version'] + 1
            save_snapshot(db, regulator, version, updated, request.role, draft['id'])
            draft.update(status='Published', published_version=version)
        else:
            require(request.entry is None, 422, 'A rejection cannot publish edits.')
            draft['status'] = 'Rejected'
        draft.update(decided_by=request.role, decided_at=now(), comment=request.comment)
        db.put('register_proposal', draft['id'], draft)
        db.event(None, 'Data use ' + draft['status'].lower(), request.role, request.comment, regulator=regulator,
                 proposal_id=draft['id'], base_version=draft['base_version'], register_version=draft.get('published_version'))
        return draft
