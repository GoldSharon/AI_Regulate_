import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import Literal

from observability import span
from publication_feed import FeedError, fetch_listing, official_url
from store import transaction


router = APIRouter(prefix='/api/monitors')
INTERVALS = {'15m': timedelta(minutes=15), 'hourly': timedelta(hours=1)}


class Schedule(BaseModel):
    cadence: Literal['15m', 'hourly', 'daily'] = 'daily'
    daily_time: str = Field(default='09:00', pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')


class Register(Schedule):
    regulator: Literal['RBI', 'SEBI', 'IRDAI']
    title: str = Field(min_length=1, max_length=160)
    url: str = Field(min_length=8, max_length=2500)


class Settings(Schedule):
    enabled: bool


def now():
    return datetime.now(timezone.utc)


def next_time(site, after):
    if site['cadence'] in INTERVALS:
        return (after + INTERVALS[site['cadence']]).isoformat()
    boundary = datetime.combine(after.date(), time.fromisoformat(site['daily_time']), timezone.utc)
    return (boundary if boundary > after else boundary + timedelta(days=1)).isoformat()


def lookup(db, site_id):
    site = db.get('monitor', site_id)
    if not site:
        raise HTTPException(404, 'Website monitor not found.')
    return site


def view(site):
    return {**{key: value for key, value in site.items() if key not in {'lease', 'expires'}},
            'running': bool(site.get('expires') and site['expires'] > now().isoformat())}


@router.get('')
def monitors():
    with transaction() as db:
        return {'monitors': [view(site) for site in sorted(db.items('monitor'), key=lambda site: site['title'].casefold())]}


@router.post('', status_code=201)
def register(request: Register):
    try:
        url = official_url(request.url, request.regulator)
    except FeedError as error:
        raise HTTPException(422, str(error)) from error
    if not request.title.strip() or url.split('?', 1)[0].lower().endswith('.pdf'):
        raise HTTPException(422, 'Provide a name and a publication listing or feed, not an individual PDF.')
    with transaction(write=True) as db:
        if any(site['url'] == url for site in db.items('monitor')):
            raise HTTPException(409, 'This website is already monitored. Edit its schedule instead.')
        site = {**request.model_dump(), 'id': uuid4().hex, 'url': url, 'title': request.title.strip(),
                'enabled': True, 'last_scan': None, 'next_scan': now().isoformat(), 'baseline_at': None,
                'new_count': 0, 'recent': [], 'message': 'First scan queued to establish the baseline.'}
        db.put('monitor', site['id'], site, new=True)
        db.event(None, 'Website monitor added', 'Intake', site['title'], monitor_id=site['id'])
    return view(site)


@router.post('/{site_id}/settings')
def settings(site_id: str, request: Settings):
    with transaction(write=True) as db:
        site = lookup(db, site_id)
        change = request.model_dump()
        if all(site[key] == value for key, value in change.items()):
            return view(site)
        was_enabled = site['enabled']
        site.update(change)
        if not site['enabled']:
            site.update(next_scan=None, lease=None, expires=None, message='Monitoring paused.')
        elif not was_enabled or not site['baseline_at']:
            site.update(next_scan=now().isoformat(), message='Scan queued.')
        else:
            site['next_scan'] = next_time(site, now())
        db.put('monitor', site_id, site)
        db.event(None, 'Website schedule updated', 'Intake', site['title'], monitor_id=site_id, **change)
    return view(site)


@router.post('/{site_id}/scan', status_code=202)
def enqueue(site_id: str):
    with transaction(write=True) as db:
        site = lookup(db, site_id)
        if not site['enabled'] or view(site)['running']:
            raise HTTPException(409, 'Resume the monitor or wait for the current scan to finish.')
        site.update(next_scan=now().isoformat(), message='Scan queued.')
        db.put('monitor', site_id, site)
    return view(site)


def due(site, timestamp):
    return (site['enabled'] and site['next_scan'] and site['next_scan'] <= timestamp and
            (not site.get('expires') or site['expires'] <= timestamp))


def claim():
    instant = now()
    timestamp = instant.isoformat()
    with transaction() as db:
        sites = [site for site in db.items('monitor') if due(site, timestamp)]
    if not sites:
        return None
    selected = min(sites, key=lambda site: site['next_scan'])
    with transaction(write=True) as db:
        site = lookup(db, selected['id'])
        if not due(site, timestamp):
            return None
        site.update(lease=uuid4().hex, expires=(instant + timedelta(minutes=2)).isoformat(), message='Scanning official listing…')
        db.put('monitor', site['id'], site)
        return site


def scan_due():
    site = claim()
    if site is None:
        return False
    entries, failure = {}, None
    try:
        with span('website.scan'):
            entries = fetch_listing(site['url'], site['regulator'])
    except FeedError as error:
        failure = str(error)
    except Exception:
        logging.exception('Website monitor could not parse a listing')
        failure = 'Unexpected scan error.'
    finished = now()
    timestamp = finished.isoformat()
    with transaction(write=True) as db:
        current = lookup(db, site['id'])
        if current.get('lease') != site['lease']:
            return True
        if failure:
            current['message'] = f'Scan failed. {failure} Will retry on schedule.'
        else:
            seen = {row[0] for row in db.execute('SELECT url FROM cw_publications WHERE monitor_id=?', (site['id'],))}
            fresh = [{'url': url, 'title': title, 'at': timestamp} for url, title in entries.items() if url not in seen]
            baseline = not current['baseline_at']
            if fresh:
                db.connection.cursor().executemany(db.sql('INSERT INTO cw_publications(monitor_id,url,title,first_seen,is_new) VALUES(?,?,?,?,?)'),
                                                  [(site['id'], item['url'], item['title'], timestamp, int(not baseline)) for item in fresh])
            if baseline:
                current.update(baseline_at=timestamp, message=f'Baseline recorded: {len(fresh)} existing publications.')
            else:
                current.update(new_count=current['new_count'] + len(fresh), recent=(fresh + current['recent'])[:20],
                               message=f'{len(fresh)} new publication(s) detected.' if fresh else 'No new publications.')
            if baseline or fresh:
                db.event(None, 'Website baseline recorded' if baseline else 'New website publications', 'Website monitor',
                         current['message'], monitor_id=site['id'], regulator=site['regulator'])
        current.update(last_scan=timestamp, next_scan=next_time(current, finished), lease=None, expires=None)
        db.put('monitor', current['id'], current)
    return True


async def worker(stop):
    while not stop.is_set():
        try:
            if await asyncio.to_thread(scan_due):
                continue
        except Exception:
            logging.exception('Website scheduler will retry')
        try:
            await asyncio.wait_for(stop.wait(), timeout=3)
        except asyncio.TimeoutError:
            pass
