import asyncio
import csv
import io
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

import assistants
import data_register
import discovery_agent
from discovery_postgres import PostgreSQLConnection
import handbook_chat
import intake_web
import observability
import semantic_index
import workflow
import website_watch
from store import ROOT, transaction


class Citation(BaseModel):
    source_id: str
    clause: str
    page: int = Field(ge=1)
    quote: str = Field(min_length=1, max_length=20000)


class HandbookRule(BaseModel):
    id: str
    version: int
    regulator: Literal['RBI', 'SEBI', 'IRDAI']
    category: str
    subcategory: str
    title: str
    text: str
    owner: str
    citations: list[Citation]


class CurrentHandbook(BaseModel):
    handbook_version: int
    rules: list[HandbookRule]


class Review(BaseModel):
    decision: Literal['approve', 'edit', 'reject']
    role: str = Field(max_length=160)
    revision: int = Field(ge=1)
    comment: str = Field(min_length=1, max_length=2000)
    proposal: str | None = Field(default=None, max_length=16000)
    citations: list[Citation] | None = Field(default=None, max_length=24)
    due_date: date | None = None


class Owner(BaseModel):
    role: str = Field(max_length=160)


class PriorTurn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    answer: str = Field(min_length=1, max_length=4000)
    rule_ids: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(default_factory=list, max_length=36)


class Question(BaseModel):
    conversation_id: UUID | None = None
    question: str = Field(min_length=2, max_length=1000)
    history: list[PriorTurn] = Field(default_factory=list, max_length=4)


class RemoteSource(BaseModel):
    url: str = Field(min_length=8, max_length=2500)
    regulator: Literal['RBI', 'SEBI', 'IRDAI']
    title: str = Field(min_length=1, max_length=200)


class ScanRequest(BaseModel):
    regulator: Literal['RBI', 'SEBI', 'IRDAI'] | None = None
    table: str | None = Field(default=None, min_length=1, max_length=255)
    ai: bool = False


class PostgreSQLScan(PostgreSQLConnection):
    regulator: Literal['RBI', 'SEBI', 'IRDAI']
    ai: bool = False


@asynccontextmanager
async def lifespan(app):
    try:
        discovery_agent.initialize()
    except HTTPException as error:
        if not os.getenv('DATABASE_URL') or error.status_code != 503:
            raise
        logging.getLogger(__name__).warning('PostgreSQL demo schema unavailable; one-time scans remain independent.')
    workflow.initialize()
    data_register.initialize()
    stop = asyncio.Event()
    workers = [asyncio.create_task(website_watch.worker(stop))]
    if os.getenv('DATABASE_URL') and os.getenv('AZURE_OPENAI_BASE_URL') and os.getenv('AZURE_OPENAI_API_KEY'):
        workers.append(asyncio.create_task(semantic_index.worker(stop)))
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*workers)


app = FastAPI(title='Clausework Lab · Mock compliance workspace', lifespan=lifespan)
app.include_router(website_watch.router)
app.include_router(data_register.router)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost', '127.0.0.1', 'testserver', '[::1]'])


@app.exception_handler(RequestValidationError)
async def validate_request(request: Request, error: RequestValidationError):
    if request.url.path.rstrip('/') == '/api/scan/postgres':
        return JSONResponse(status_code=422, content={'detail': 'Invalid connection settings. Check the host, port, database, username, password, schema, TLS mode and regulator.'})
    return await request_validation_exception_handler(request, error)


@app.get('/api/workspace')
def workspace():
    data = workflow.workspace(observability.export_enabled, 'Live LLM' if os.getenv('CLAUSEWORK_LIVE_LLM') == '1' else 'Offline demo')
    return {**data, 'trace_previews': observability.export_enabled and os.getenv('CLAUSEWORK_TRACE_PREVIEWS') == '1'}


@app.get('/api/sources/{source_id}/pdf')
def original_pdf(source_id: str):
    with transaction() as db:
        row = workflow.require(db.execute('SELECT content FROM cw_documents WHERE id=?', (source_id,)).fetchone(), 404, 'Source not found.')
    return Response(bytes(row[0]), media_type='application/pdf', headers={'Content-Disposition': 'inline; filename="circular.pdf"', 'X-Content-Type-Options': 'nosniff'})


@app.post('/api/sources/{source_id}/ingest')
def intake(source_id: str):
    return workflow.ingest(source_id)


@app.post('/api/intake/pdf')
def upload(file: UploadFile = File(), regulator: str = Form(), title: str = Form(max_length=200)):
    with file.file:
        raw = file.file.read(intake_web.LIMIT + 1)
    workflow.require(len(raw) <= intake_web.LIMIT, 413, 'The PDF must be 8 MiB or smaller.')
    return workflow.upload(raw, title.strip() or 'Uploaded circular', regulator)


@app.post('/api/intake/url')
def remote(source: RemoteSource):
    with observability.span('circular.website_intake'):
        raw, url = intake_web.download(source.url, source.regulator)
    return workflow.upload(raw, source.title.strip() or 'Website circular', source.regulator, url)


@app.post('/api/findings/{finding_id}/decision')
def decide(finding_id: str, review: Review):
    return workflow.decide(finding_id, review)


@app.post('/api/tasks/{task_id}/complete')
def complete(task_id: str, request: Owner):
    with observability.span('task.complete'), transaction(write=True) as db:
        task = workflow.require(db.get('task', task_id), 404, 'Task not found.')
        workflow.require(request.role == task['owner'], 403, 'Only the assigned demo owner can close this task.')
        workflow.require(task['status'] == 'Open', 409, 'This task is already closed.')
        task['status'] = 'Completed'
        db.put('task', task_id, task)
        db.event(task['finding_id'], 'Owner task completed', request.role, task['title'])
        return task


@app.get('/api/handbook/current', response_model=CurrentHandbook)
def current_handbook(regulator: Literal['RBI', 'SEBI', 'IRDAI']):
    with transaction() as db:
        handbook = db.handbook()
    return {'handbook_version': handbook['version'], 'rules': [rule for rule in handbook['rules'] if rule['regulator'] == regulator]}


@app.get('/api/handbook/{version}.csv')
def export(version: int, regulator: Literal['RBI', 'SEBI', 'IRDAI'] | None = None):
    with transaction() as db:
        handbook = workflow.require(db.get('handbook', version), 404, 'Published version not found.')
    fields = ['id', 'version', 'regulator', 'category', 'subcategory', 'title', 'text', 'owner', 'citations']
    buffer = io.StringIO(newline='')
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction='ignore')
    writer.writeheader()
    for rule in handbook['rules']:
        if regulator is not None and rule['regulator'] != regulator:
            continue
        item = {**rule, 'citations': json.dumps(rule.get('citations', []), ensure_ascii=False)}
        writer.writerow({key: "'" + value if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')) else value for key, value in item.items()})
    scope = f'-{regulator}' if regulator else ''
    return Response(buffer.getvalue(), media_type='text/csv', headers={'Content-Disposition': f'attachment; filename="handbook{scope}-v{version}.csv"'})


def load_published_handbook():
    with transaction() as db:
        return db.handbook()


def current_handbook_version():
    with transaction() as db:
        return db.execute("SELECT MAX(CAST(id AS INTEGER)) FROM cw_records WHERE bucket='handbook'").fetchone()[0]


@app.post('/api/ask')
def ask(request: Question):
    question = request.question.strip()
    workflow.require(len(question) >= 2, 422, 'Enter a question of at least two characters.')
    try:
        return assistants.ask(question, load_published_handbook, history=[turn.model_dump() for turn in request.history],
                              conversation_id=request.conversation_id, current_version=current_handbook_version)
    except handbook_chat.EditionChanged as exc:
        raise HTTPException(409, str(exc)) from None
    except handbook_chat.ChatUnavailable as exc:
        raise HTTPException(503, str(exc)) from None
    except handbook_chat.InvalidAnswer as exc:
        raise HTTPException(502, str(exc)) from None


@app.get('/api/scan/catalog')
def scan_catalog():
    return discovery_agent.catalog()


def scan_policies(regulator):
    with transaction() as db:
        versions, entries = data_register.scan_register(db, regulator)
        return entries, db.handbook()['rules'], versions


@app.post('/api/scan/postgres')
def scan_postgres(request: PostgreSQLScan):
    entries, rules, versions = scan_policies(request.regulator)
    return discovery_agent.scan(entries, rules, regulator=request.regulator, ai=request.ai,
                                register_versions=versions, connection=request)


@app.post('/api/scan')
def scan(request: ScanRequest = ScanRequest()):
    data_uses, rules, versions = scan_policies(request.regulator)
    try:
        return discovery_agent.scan(data_uses, rules, register_versions=versions, **request.model_dump())
    except LookupError:
        raise HTTPException(404, 'Table is not in the selected demo scope.') from None


dist = Path(ROOT, 'ui', 'dist')
if dist.is_dir():
    app.mount('/', StaticFiles(directory=dist, html=True), name='workspace')
