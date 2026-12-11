"""Read PostgreSQL catalog metadata, never application rows or caller-provided SQL.

CLAUSEWORK_SCAN_TARGETS is a comma-separated replacement for the defaults, not an
addition. An empty setting denies all targets. When unset, only localhost and
127.0.0.1 on 5432 and CLAUSEWORK_PG_PORT (default 55438) are allowed. List exact
host:port pairs, using [address]:port for IPv6. Remote hosts require verify-full.
"""

import ipaddress
import os
import re
from contextlib import contextmanager
from typing import Literal

import psycopg
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator, model_validator

import store
from observability import span, trace_output


DEMO_SCHEMA = 'cw_discovery_demo'
MAX_TABLES = 64
MAX_FIELDS = 1024
_SEED = (
    'CREATE TABLE cw_discovery_demo.rbi__customer_profiles '
    '(customer_id text PRIMARY KEY, email text, contact_list text, biometric_template bytea)',
    'CREATE TABLE cw_discovery_demo.sebi__broker_alerts '
    '(account_ref text PRIMARY KEY, email text, tax_identifier text, campaign_code text)',
    'CREATE TABLE cw_discovery_demo.irdai__claim_intake '
    '(policy_number text PRIMARY KEY, diagnosis_notes text, beneficiary_phone text)',
)
_SCHEMA_USAGE = '''SELECT pg_catalog.has_schema_privilege(oid, 'USAGE')
                   FROM pg_catalog.pg_namespace WHERE nspname = %s'''
_TABLES = '''SELECT table_name::text FROM information_schema.tables
             WHERE table_schema = %s AND table_type = 'BASE TABLE'
               AND (%s::text IS NULL OR table_name::text = %s::text)
             ORDER BY table_name COLLATE "C" LIMIT %s'''
_FIELDS = '''SELECT table_name::text, column_name::text,
                    COALESCE(domain_name::text, CASE WHEN data_type = 'USER-DEFINED' THEN udt_name::text
                                                    ELSE data_type END)
             FROM information_schema.columns
             WHERE table_schema = %s AND table_name::text = ANY(%s::text[])
             ORDER BY table_name COLLATE "C", ordinal_position LIMIT %s'''


def _catalog_identifier(value):
    try:
        return 0 < len(value) <= 63 and '\x00' not in value and len(value.encode('utf-8')) <= 63
    except UnicodeEncodeError:
        return False


class PostgreSQLConnection(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, hide_input_in_errors=True)

    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=5432, ge=1, le=65535, strict=True)
    database: str
    username: str
    password: SecretStr = Field(repr=False, exclude=True)
    schema_name: str = 'public'
    sslmode: Literal['verify-full', 'require', 'disable'] = 'verify-full'

    @model_validator(mode='wrap')
    @classmethod
    def _redact_errors(cls, value, handler):
        try:
            return handler(value)
        except ValidationError:
            pass
        raise ValidationError.from_exception_data(cls.__name__, [
            {'type': 'value_error', 'loc': (), 'input': None,
             'ctx': {'error': ValueError('Invalid PostgreSQL scan settings.')}},
        ], hide_input=True)

    @field_validator('host')
    @classmethod
    def _single_host(cls, value):
        if '%' not in value:
            try:
                return str(ipaddress.ip_address(value))
            except ValueError:
                pass
        if not all(re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?', label)
                   for label in value.split('.')):
            raise ValueError('Expected a single TCP host.')
        return value.lower()

    @field_validator('database', 'username', 'schema_name')
    @classmethod
    def _identifier(cls, value):
        if not value.strip() or not _catalog_identifier(value):
            raise ValueError('Expected a PostgreSQL identifier.')
        return value

    @field_validator('database')
    @classmethod
    def _database_name(cls, value):
        if '=' in value or '://' in value:
            raise ValueError('Connection strings are not accepted.')
        return value

    @field_validator('schema_name')
    @classmethod
    def _user_schema(cls, value):
        if value.lower().startswith('pg_') or value.lower() == 'information_schema':
            raise ValueError('Expected a non-system schema.')
        return value

    @field_validator('password')
    @classmethod
    def _explicit_password(cls, value):
        secret = value.get_secret_value()
        if not secret or '\x00' in secret or len(secret.encode('utf-8')) > 4096:
            raise ValueError('An explicit password is required.')
        return value


def initialize_demo():
    """Schema existence is the seed marker; the store serializes first writers."""
    if not os.getenv('DATABASE_URL'):
        return
    try:
        with store.transaction(write=True) as db:
            db.execute('SET LOCAL search_path = pg_catalog')
            usage = db.execute(_SCHEMA_USAGE, (DEMO_SCHEMA,)).fetchone()
            if usage is None:
                db.execute('CREATE SCHEMA cw_discovery_demo')
                for statement in _SEED:
                    db.execute(statement)
            elif not usage[0]:
                raise HTTPException(503, 'The PostgreSQL discovery demo schema is inaccessible.')
    except (psycopg.Error, OSError, ValueError):
        raise HTTPException(503, 'Could not initialize the PostgreSQL discovery demo schema.') from None


@contextmanager
def _demo_reader():
    if not os.getenv('DATABASE_URL'):
        raise HTTPException(503, 'The PostgreSQL discovery demo is not configured.')
    try:
        with store.transaction() as db:
            db.execute('SET LOCAL search_path = pg_catalog')
            db.execute("SET LOCAL statement_timeout = '5s'")
            if db.execute(_SCHEMA_USAGE, (DEMO_SCHEMA,)).fetchone() != (True,):
                raise HTTPException(503, 'The PostgreSQL discovery demo schema is missing or inaccessible.')
            yield db
    except (psycopg.Error, OSError, ValueError):
        raise HTTPException(503, 'Could not read the PostgreSQL discovery demo catalog.') from None


def _tables(db, schema, table=None):
    with span('discovery.list_tables'):
        rows = []
        if table is None or _catalog_identifier(table):
            rows = db.execute(_TABLES, (schema, table, table, MAX_TABLES + 1)).fetchall()
        if len(rows) > MAX_TABLES:
            raise HTTPException(413, 'The schema exceeds the discovery table limit.')
        trace_output({'table_count': len(rows)})
        return [name for name, in rows]


def _demo_table(name):
    prefix, delimiter, short = name.partition('__')
    if delimiter and prefix in {'rbi', 'sebi', 'irdai'}:
        return {'id': name, 'regulator': prefix.upper(), 'name': short}
    return {'id': name, 'regulator': 'Unassigned', 'name': name}


def _fields(db, schema, tables):
    with span('discovery.fetch_schema'):
        by_id = {table['id']: table for table in tables}
        rows = db.execute(_FIELDS, (schema, list(by_id), MAX_FIELDS + 1)).fetchall() if by_id else []
        if len(rows) > MAX_FIELDS:
            raise HTTPException(413, 'The schema exceeds the discovery column limit.')
        trace_output({'field_count': len(rows)})
        return [{'regulator': by_id[name]['regulator'], 'table': by_id[name]['name'], 'field': column, 'type': kind}
                for name, column, kind in rows]


def list_demo_tables():
    with _demo_reader() as db:
        return [_demo_table(name) for name in _tables(db, DEMO_SCHEMA)]


def read_demo(regulator=None, table=None):
    with _demo_reader() as db:
        tables = [_demo_table(name) for name in _tables(db, DEMO_SCHEMA, table)]
        if regulator:
            tables = [item for item in tables if item['regulator'] == regulator]
        if table is not None and not tables:
            raise LookupError('Table is not in the selected demo scope.')
        return tables, _fields(db, DEMO_SCHEMA, tables)


def _custom_options(connection):
    """Use only the approved TCP endpoint and supplied credentials, not ambient libpq settings."""
    host, port = connection.host, connection.port
    configured = os.getenv('CLAUSEWORK_SCAN_TARGETS')
    if configured is None:
        allowed = host in {'127.0.0.1', 'localhost'} and str(port) in {'5432', os.getenv('CLAUSEWORK_PG_PORT', '55438')}
    else:
        target = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
        allowed = target in {entry.strip().lower() for entry in configured.split(',')}
    if not allowed:
        raise HTTPException(403, 'This PostgreSQL scan target is not allowed.')
    try:
        address = ipaddress.ip_address('127.0.0.1' if host == 'localhost' else host)
    except ValueError:
        address = None
    if not (address and address.is_loopback) and connection.sslmode != 'verify-full':
        raise HTTPException(422, 'Remote PostgreSQL scans require verify-full TLS.')

    overridden = {'PGHOST', 'PGPORT', 'PGUSER', 'PGPASSWORD', 'PGDATABASE', 'PGPASSFILE', 'PGOPTIONS', 'PGSSLMODE'}
    if any(key.startswith('PG') and key not in overridden for key in os.environ):
        raise HTTPException(503, 'Custom scans require isolated PostgreSQL client settings.')
    return dict(host=host, hostaddr=str(address) if address else None, port=port, dbname=connection.database,
                user=connection.username, password=connection.password.get_secret_value(), passfile=os.devnull,
                sslmode=connection.sslmode, sslcertmode='disable', gssencmode='disable',
                require_auth='scram-sha-256,md5,password,none', connect_timeout=5, client_encoding='UTF8',
                options='-csearch_path=pg_catalog -cdefault_transaction_read_only=on -cstatement_timeout=5000 -clock_timeout=2000')


def read_custom(connection: PostgreSQLConnection, regulator: str):
    options = _custom_options(connection)
    try:
        with psycopg.connect(**options) as db:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            if db.execute(_SCHEMA_USAGE, (connection.schema_name,)).fetchone() != (True,):
                raise HTTPException(422, 'The requested PostgreSQL schema is missing or inaccessible.')
            tables = [{'id': name, 'regulator': regulator, 'name': name} for name in _tables(db, connection.schema_name)]
            return tables, _fields(db, connection.schema_name, tables)
    except (psycopg.Error, OSError, ValueError):
        raise HTTPException(502, 'Could not connect to PostgreSQL or read its catalog. Check the connection settings and access.') from None
