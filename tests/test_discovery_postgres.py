import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from typing import Literal
from unittest.mock import patch

import psycopg
from fastapi import HTTPException
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import ValidationError

import discovery_postgres as adapter
import observability


def connection(**changes):
    settings = dict(host='localhost', database='scan_test', username='reader', password='test-only-credential')
    return adapter.PostgreSQLConnection(**{**settings, **changes})


def clean_environment():
    return patch.dict(os.environ, {key: value for key, value in os.environ.items() if not key.startswith('PG')
        and key not in {'DATABASE_URL', 'CLAUSEWORK_PG_PORT', 'CLAUSEWORK_SCAN_TARGETS'}}, clear=True)


class ConnectionSecurityTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(clean_environment())

    def test_subclass_and_errors_never_echo_input(self):
        class PostgreSQLScan(adapter.PostgreSQLConnection):
            regulator: Literal['RBI', 'SEBI', 'IRDAI']
            ai: bool = False

        values = dict(host='localhost', database='scan_test', username='reader', password='private-test-marker', regulator='SEBI')
        scan = PostgreSQLScan(**values)
        self.assertEqual((scan.regulator, scan.ai, scan.sslmode, scan.schema_name, scan.port), ('SEBI', False, 'verify-full', 'public', 5432))
        self.assertEqual(scan.password.get_secret_value(), values['password'])
        self.assertNotIn(values['password'], repr(scan) + scan.model_dump_json())
        for invalid in ({'host': '/tmp'}, {'host': 'a,b'}, {'host': 'host port=99'}, {'host': 'user@host'},
                        {'host': '127.0.0.1\x00'}, {'host': 'fe80::1%eth0'}, {'port': 65536}, {'port': 0},
                        {'database': 'host=elsewhere'}, {'database': 'postgresql://elsewhere/db'},
                        {'username': ''}, {'password': ''}, {'password': 'partial\x00secret'}, {'password': values},
                        {'schema_name': 'x' * 64}, {'sslmode': 'prefer'}, {'regulator': 'private-test-marker'},
                        {'private-test-marker': 'unexpected'}, {'options': '-csearch_path=public'}):
            with self.subTest(keys=list(invalid)), self.assertRaises(ValidationError) as raised:
                PostgreSQLScan(**{**values, **invalid})
            error = raised.exception
            self.assertNotIn(values['password'], str(error) + error.json() + str(error.errors()))
            self.assertIsNone(error.errors()[0]['input'])

    def test_reject_system_schemas(self):
        for name in ('information_schema', 'pg_catalog', 'pg_toast', 'pg_temp', 'pg_temp_7', 'pg_toast_temp_7'):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                connection(schema_name=name)

    def test_targets_and_tls_checked_before_connect(self):
        for host in ('localhost', '127.0.0.1'):
            for port in (5432, 55438):
                options = adapter._custom_options(connection(host=host, port=port, sslmode='disable'))
                self.assertEqual(options['hostaddr'], '127.0.0.1')
        os.environ['CLAUSEWORK_PG_PORT'] = '12345'
        self.assertEqual(adapter._custom_options(connection(port=12345))['port'], 12345)
        with patch.object(psycopg, 'connect') as connect:
            with self.assertRaises(HTTPException):
                adapter.read_custom(connection(port=55438), 'RBI')
            os.environ['CLAUSEWORK_SCAN_TARGETS'] = ' db.example.invalid:6543, [::1]:5432 '
            self.assertEqual(adapter._custom_options(connection(host='::1', sslmode='disable'))['hostaddr'], '::1')
            remote = connection(host='DB.EXAMPLE.INVALID', port=6543)
            options = adapter._custom_options(remote)
            self.assertEqual((options['host'], options['sslmode'], options['gssencmode']), ('db.example.invalid', 'verify-full', 'disable'))
            for denied in (connection(), connection(host='db.example.invalid'), connection(host='other.example.invalid', port=6543),
                           connection(host='db.example.invalid', port=6543, sslmode='require'),
                           connection(host='db.example.invalid', port=6543, sslmode='disable')):
                with self.assertRaises(HTTPException) as raised:
                    adapter.read_custom(denied, 'RBI')
                self.assertIn(raised.exception.status_code, (403, 422))
            os.environ['CLAUSEWORK_SCAN_TARGETS'] = ''
            with self.assertRaises(HTTPException):
                adapter.read_custom(connection(), 'RBI')
            connect.assert_not_called()

    def test_ambient_secrets_and_driver_errors(self):
        secret = 'ambient-test-marker'
        os.environ.update(PGPASSWORD=secret, DATABASE_URL=secret, PGOPTIONS=secret, PGPASSFILE=secret, PGUSER=secret)
        options = adapter._custom_options(connection())
        self.assertNotIn(secret, str(options))
        self.assertEqual(options['passfile'], os.devnull)
        for key in ('PGSERVICE', 'PGHOSTADDR', 'PGSSLKEY', 'PGSSLCERT'):
            with patch.dict(os.environ, {key: secret}), patch.object(psycopg, 'connect') as connect, self.assertRaises(HTTPException):
                adapter.read_custom(connection(), 'RBI')
            connect.assert_not_called()
        with patch.object(psycopg, 'connect', side_effect=psycopg.OperationalError(secret)):
            for action in (lambda: adapter.read_custom(connection(), 'RBI'), adapter.initialize_demo, adapter.list_demo_tables):
                with self.assertRaises(HTTPException) as raised:
                    action()
                self.assertNotIn(secret, str(raised.exception))
                self.assertTrue(raised.exception.__suppress_context__)

    def test_no_sqlite_fallback(self):
        with patch.object(adapter.store, 'transaction') as transaction:
            adapter.initialize_demo()
            for action in (adapter.list_demo_tables, adapter.read_demo):
                with self.assertRaises(HTTPException) as raised:
                    action()
                self.assertEqual(raised.exception.status_code, 503)
            transaction.assert_not_called()


class DisposablePostgresTest(unittest.TestCase):
    """Private tmpfs cluster, random password and random loopback port; never use an existing database."""

    @classmethod
    def setUpClass(cls):
        if not shutil.which('docker') or subprocess.run(['docker', 'info'], capture_output=True).returncode:
            raise unittest.SkipTest('Disposable PostgreSQL tests require a working Docker daemon.')
        cls.enterClassContext(clean_environment())
        cls.password = secrets.token_urlsafe(24)
        container = subprocess.check_output(['docker', 'run', '--rm', '-d', '--tmpfs', '/var/lib/postgresql/data',
            '-p', '127.0.0.1::5432', '-e', 'POSTGRES_PASSWORD', '-e', 'POSTGRES_DB=scan_test', 'postgres:16'],
            env={**os.environ, 'POSTGRES_PASSWORD': cls.password}, text=True).strip()
        cls.addClassCleanup(subprocess.run, ['docker', 'rm', '-f', '-v', container], capture_output=True, check=True)
        endpoint = subprocess.check_output(['docker', 'port', container, '5432/tcp'], text=True).strip()
        cls.port = int(endpoint.removeprefix('127.0.0.1:'))
        cls.url = make_conninfo(host='127.0.0.1', port=cls.port, dbname='scan_test', user='postgres',
                                password=cls.password, sslmode='disable', connect_timeout=2)
        deadline = time.monotonic() + 45
        while True:
            try:
                with psycopg.connect(cls.url) as db:
                    db.execute(sql.SQL('CREATE ROLE reader LOGIN PASSWORD {}').format(sql.Literal(cls.password)))
                break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('Disposable PostgreSQL did not become ready.') from None
                time.sleep(0.2)

    def setUp(self):
        self.enterContext(patch.dict(os.environ, DATABASE_URL=self.url, CLAUSEWORK_SCAN_TARGETS=f'127.0.0.1:{self.port}'))
        with psycopg.connect(self.url) as db:
            db.execute('DROP SCHEMA IF EXISTS cw_discovery_demo CASCADE')

    def custom(self, **changes):
        return connection(**{**dict(host='127.0.0.1', port=self.port, password=self.password, sslmode='disable'), **changes})

    def test_concurrent_seed_empty_and_fixture_parity(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda _: adapter.initialize_demo(), range(3)))
        tables, fields = adapter.read_demo()
        self.assertEqual(tables, adapter.list_demo_tables())
        with closing(sqlite3.connect(':memory:')) as fixture, psycopg.connect(self.url) as db:
            fixture.executescript((adapter.store.ROOT / 'data/discovery_demo.sql').read_text())
            expected_tables, expected_fields = [], []
            for name, in fixture.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"):
                regulator, short = name.split('__')
                expected_tables.append(dict(id=name, regulator=regulator.upper(), name=short))
                for column, kind in fixture.execute('SELECT name, type FROM pragma_table_info(?) ORDER BY cid', (name,)):
                    expected_fields.append(dict(regulator=regulator.upper(), table=short, field=column, type={'TEXT': 'text', 'BLOB': 'bytea'}[kind]))
                self.assertEqual(db.execute(sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(adapter.DEMO_SCHEMA, name))).fetchone(), (0,))
        self.assertEqual((tables, fields), (expected_tables, expected_fields))
        self.assertEqual(adapter.read_demo('SEBI', 'sebi__broker_alerts')[0], [tables[-1]])
        for name in ('sebi__broker_alerts', 'unknown', 'invalid\x00name', '\ud800', 'x' * 64):
            with self.assertRaises(LookupError):
                adapter.read_demo('RBI', name)

    def test_drift_persists_even_if_all_seed_tables_dropped(self):
        with self.assertRaises(HTTPException) as raised:
            adapter.list_demo_tables()
        self.assertEqual(raised.exception.status_code, 503)
        adapter.initialize_demo()
        with psycopg.connect(self.url) as db:
            db.execute('ALTER TABLE cw_discovery_demo.rbi__customer_profiles ADD COLUMN phone text')
            db.execute('DROP TABLE cw_discovery_demo.sebi__broker_alerts')
            db.execute('CREATE TABLE cw_discovery_demo.unowned (marker text)')
            db.execute("INSERT INTO cw_discovery_demo.unowned VALUES ('row-value-never-in-report')")
            db.execute('CREATE VIEW cw_discovery_demo.ignored AS SELECT 1 AS marker')
        adapter.initialize_demo()
        tables, fields = adapter.read_demo()
        self.assertIn(dict(id='unowned', regulator='Unassigned', name='unowned'), tables)
        self.assertEqual({row['id'] for row in tables}, {'rbi__customer_profiles', 'irdai__claim_intake', 'unowned'})
        self.assertEqual(adapter.read_demo('RBI')[1][-1]['field'], 'phone')
        self.assertNotIn('row-value-never-in-report', str(fields))
        with psycopg.connect(self.url) as db:
            db.execute('DROP TABLE cw_discovery_demo.rbi__customer_profiles, cw_discovery_demo.irdai__claim_intake, cw_discovery_demo.unowned')
        adapter.initialize_demo()
        self.assertEqual(adapter.read_demo(), ([], []))

    def test_custom_column_grants_exact_names_and_count_only_telemetry(self):
        with psycopg.connect(self.url) as db:
            db.execute('CREATE SCHEMA "Case.Scope"')
            db.execute('GRANT USAGE ON SCHEMA "Case.Scope" TO reader')
            db.execute('CREATE TABLE "Case.Scope"."rbi__Mail Box" ("Byte Field" bytea, "Private Field" text)')
            db.execute('GRANT INSERT ("Byte Field") ON "Case.Scope"."rbi__Mail Box" TO reader')
            db.execute('CREATE TABLE "Case.Scope".hidden (marker text)')
            db.execute('CREATE VIEW "Case.Scope".not_a_table AS SELECT 1 AS marker')
            db.execute('CREATE MATERIALIZED VIEW "Case.Scope".not_a_base_table AS SELECT 1 AS marker')
            db.execute('GRANT SELECT ON "Case.Scope".not_a_table, "Case.Scope".not_a_base_table TO reader')
            db.execute('CREATE TABLE public."rbi__Mail Box" (wrong_scope text)')
            db.execute('GRANT SELECT ON public."rbi__Mail Box" TO reader')
            db.execute('CREATE SCHEMA no_usage')
            db.execute('CREATE TABLE no_usage.secret_name (hidden text)')
            db.execute('GRANT SELECT ON no_usage.secret_name TO reader')
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        self.addCleanup(provider.shutdown)
        with patch.object(observability, '_tracer', provider.get_tracer('catalog-test')):
            tables, fields = adapter.read_custom(self.custom(schema_name='Case.Scope'), 'IRDAI')
        self.assertEqual(tables, [dict(id='rbi__Mail Box', regulator='IRDAI', name='rbi__Mail Box')])
        self.assertEqual(fields, [dict(regulator='IRDAI', table='rbi__Mail Box', field='Byte Field', type='bytea')])
        spans = exporter.get_finished_spans()
        self.assertEqual([item.name for item in spans], ['discovery.list_tables', 'discovery.fetch_schema'])
        for item, count in zip(spans, ('table_count', 'field_count')):
            self.assertEqual(json.loads(item.attributes['langwatch.output'])['value'], {count: 1})
            for private in ('Case.Scope', 'Mail Box', 'Byte Field', self.password, 'IRDAI'):
                self.assertNotIn(private, str(dict(item.attributes)) + str(item.events))
        for name in ('no_usage', 'missing_scope', "Case.Scope'", 'case.scope'):
            with self.assertRaises(HTTPException) as raised:
                adapter.read_custom(self.custom(schema_name=name), 'IRDAI')
            self.assertEqual(raised.exception.status_code, 422)
            self.assertNotIn(name, raised.exception.detail)

    def test_read_limits_fail_without_partial_results(self):
        adapter.initialize_demo()
        custom = self.custom(username='postgres', schema_name=adapter.DEMO_SCHEMA)
        for attribute, limit in (('MAX_TABLES', 2), ('MAX_FIELDS', 10)):
            with patch.object(adapter, attribute, limit):
                for action in (adapter.read_demo, lambda: adapter.read_custom(custom, 'SEBI')):
                    with self.assertRaises(HTTPException) as raised:
                        action()
                    self.assertEqual(raised.exception.status_code, 413)
                self.assertEqual(len(adapter.read_demo('RBI', 'rbi__customer_profiles')[1]), 4)
        with patch.object(adapter, 'MAX_FIELDS', 11), patch.object(adapter, 'MAX_TABLES', 3):
            self.assertEqual(len(adapter.read_custom(custom, 'SEBI')[1]), 11)

    def test_wrong_credentials_and_required_tls_fail_safely(self):
        for settings in (self.custom(password='wrong-test-marker'), self.custom(sslmode='verify-full')):
            with self.assertRaises(HTTPException) as raised:
                adapter.read_custom(settings, 'SEBI')
            self.assertEqual(raised.exception.status_code, 502)
            for private in (self.password, 'wrong-test-marker', '127.0.0.1', 'reader', 'scan_test'):
                self.assertNotIn(private, raised.exception.detail)
