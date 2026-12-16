"""Dated profile inventory and resumable sequential collection from observed UI data."""
import argparse
from collections import deque
from contextlib import ExitStack
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import time
import sqlite3

from .browser import open_browser, busy
from .config import settings
from .policy import BROWSER_FAULT, SOURCE_EXHAUSTED
from .graph import parse_body
from .collector import Options, collect, challenge
from .discovery import extract_posts, merge_post, username, DiscoveryError
from .facts import walk_dicts
from .pagination import relevant, jsonish


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)


def in_period(post, start, end):
    return start <= post['timestamp'] < end


def inventory(handle, profile, path, start, end, pace=10, max_rounds=120, patience=4):
    queue = deque()
    seen = set()
    posts = {}
    public = False
    blocked = None
    old_batches = 0
    stale = 0
    report = dict(username=handle, start_utc=datetime.fromtimestamp(start, timezone.utc).isoformat(),
                  end_exclusive_utc=datetime.fromtimestamp(end, timezone.utc).isoformat(),
                  status='running', scope='observed_public_profile_feed', posts=[], responses=0)

    def capture(response):
        nonlocal blocked
        if relevant(response.url):
            report['responses'] += 1
            if response.status in (401, 403, 429):
                blocked = f'http_{response.status}'
            elif len(queue) < 100:
                queue.append(response)
            else:
                blocked = 'response_queue_limit'

    def consume(payload):
        nonlocal public
        if challenge(payload):
            raise DiscoveryError('challenge_or_login')
        # Handle serialized JSON in bootstrap envelopes as well as ordinary responses.
        candidates = [payload]
        for node in walk_dicts(payload):
            if any(k in node for k in ('is_private', 'edge_owner_to_timeline_media',
                                      'xdt_api__v1__feed__user_timeline_graphql_connection')):
                candidates.append(node)
        # Follower e categoria del profilo, quando il payload li porta: servono a scegliere gli account.
        for node in walk_dicts(payload):
            if str(node.get('username', '')).lower() == handle:
                count = node.get('follower_count')
                if count is None and isinstance(node.get('edge_followed_by'), dict):
                    count = node['edge_followed_by'].get('count')
                if isinstance(count, int) and not isinstance(count, bool):
                    report['followers'] = count
                if isinstance(node.get('category_name'), str):
                    report['category'] = node['category_name']
                # biografia e contatti pubblici: servono a verificare ruolo, citta' e paese
                for k_in, k_out in (('biography', 'bio'), ('full_name', 'full_name'), ('external_url', 'external_url'),
                                    ('public_email', 'email'), ('business_email', 'email'), ('city_name', 'city'),
                                    ('is_verified', 'verified'), ('is_business_account', 'business'),
                                    ('media_count', 'media_count'), ('following_count', 'following')):
                    v = node.get(k_in)
                    if v not in (None, '') and k_out not in report:
                        report[k_out] = v
                if 'bio_links' not in report and isinstance(node.get('bio_links'), list):
                    report['bio_links'] = [b.get('url') for b in node['bio_links'] if isinstance(b, dict) and b.get('url')]
                if 'media_count' not in report and isinstance(node.get('edge_owner_to_timeline_media'), dict):
                    c = node['edge_owner_to_timeline_media'].get('count')
                    if isinstance(c, int):
                        report['media_count'] = c
        for candidate in candidates:
            found, visible = extract_posts(candidate, handle)
            if visible is False:
                raise DiscoveryError('private_profile')
            public = public or visible is True
            for p in found:
                posts[p['shortcode']] = merge_post(posts.get(p['shortcode']), p)

    try:
        with open_browser('camoufox', profile) as context:
            page = context.new_page()
            page.on('response', capture)
            response = page.goto(f'https://www.instagram.com/{handle}/', wait_until='domcontentloaded', timeout=60000)
            if response and response.status >= 400:
                raise DiscoveryError(f'http_{response.status}')
            for round_number in range(max_rounds):
                previous = set(posts)
                page.wait_for_timeout(pace * 1000)
                if blocked:
                    raise DiscoveryError(blocked)
                if any(s in page.url for s in ('/accounts/login', '/challenge', '/checkpoint')):
                    raise DiscoveryError('challenge_or_login')
                while queue:
                    r = queue.popleft()
                    if not jsonish(r.headers.get('content-type', '')):
                        continue
                    body = r.body()
                    if len(body) < 16000000:
                        try:
                            payload = parse_body(body.decode("utf-8"))
                        except ValueError:
                            continue
                        if payload is None:
                            continue
                        consume(payload)
                for blob in page.locator('script[type="application/json"]').evaluate_all(
                    'nodes => nodes.slice(0,120).map(n=>n.textContent).filter(t=>t.length<16000000)'):
                    digest = hashlib.sha256(blob.encode()).hexdigest()
                    if digest in seen:
                        continue
                    seen.add(digest)
                    try:
                        payload = json.loads(blob)
                    except ValueError:
                        continue
                    consume(payload)
                fresh = [p for code, p in posts.items() if code not in previous]
                stale = stale + 1 if not fresh else 0
                if fresh:
                    old_batches = old_batches + 1 if all(p['timestamp'] < start for p in fresh) else 0
                report.update(public_verified=public, rounds=round_number+1,
                              observed_posts=len(posts), oldest_observed=min((p['published_at'] for p in posts.values()), default=None),
                              posts=sorted((p for p in posts.values() if in_period(p,start,end)), key=lambda p:p['timestamp'], reverse=True))
                save(path, report)
                print(f'Inventory @{handle}: {len(posts)} observed, {len(report["posts"])} in range', flush=True)
                if old_batches >= 2 and public:
                    report['status'] = 'date_boundary_observed'
                    break
                if stale >= patience:
                    report['status'] = 'feed_stalled_partial'
                    break
                if round_number >= 2 and not public:
                    raise DiscoveryError('public_status_unverified')
                # Scroll only the profile to ask its normal UI for another feed page.
                page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
            else:
                report['status'] = 'round_limit_partial'
    except BaseException as exc:
        report.update(status='interrupted' if isinstance(exc, KeyboardInterrupt) else 'error', error_type=type(exc).__name__)
        if isinstance(exc, DiscoveryError):
            report['stop_reason'] = str(exc)
        raise
    finally:
        save(path, report)
    if not public:
        raise DiscoveryError('public_status_unverified')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('username')
    parser.add_argument('--job-id', help=argparse.SUPPRESS)
    parser.add_argument('--since', required=True, help='Inclusive ISO date, UTC')
    parser.add_argument('--until', required=True, help='Exclusive ISO date, UTC')
    parser.add_argument('--collect', action='store_true')
    parser.add_argument('--reuse-inventory', action='store_true')
    parser.add_argument('--max-posts', type=int, help='Visita solo i primi N post del periodo, dal piu recente')
    parser.add_argument('--pace', type=float, default=10, help='Secondi minimi fra una richiesta e la successiva')
    parser.add_argument('--seconds', type=int, default=900, help='Tetto di tempo per singolo post')
    parser.add_argument('--patience', type=int, default=4, help='Giri senza post nuovi prima di arrendersi')
    parser.add_argument('--max-rounds', type=int, default=120, help='Giri di scroll al massimo nel censimento')
    args = parser.parse_args()
    if args.max_posts is not None and args.max_posts <= 0:
        parser.error('--max-posts vuole un intero positivo')
    if not 5 <= args.pace <= 3600:
        parser.error('Il pacing deve essere tra 5 e 3600 secondi')
    if not 60 <= args.seconds <= 7200:
        parser.error('Il tetto per post deve essere tra 60 e 7200 secondi')
    handle = username(args.username)
    try:
        if len(args.since) != 10 or len(args.until) != 10:
            raise ValueError('Formato data non valido')
        start = datetime.combine(date.fromisoformat(args.since), datetime.min.time(), timezone.utc).timestamp()
        end = datetime.combine(date.fromisoformat(args.until), datetime.min.time(), timezone.utc).timestamp()
    except ValueError:
        parser.error('Usa date valide nel formato AAAA-MM-GG')
    if start >= end:
        parser.error('since must precede until')
    config = settings()
    data, profile = config.data, config.profile()
    folder = data/'campaigns'/f'{handle}-{args.since}-{args.until}'
    manifest = folder/'inventory.json'
    if args.reuse_inventory:
        if not manifest.exists():
            parser.error(f'Nessun censimento salvato in {folder}. Togli --reuse-inventory per farne uno.')
        report = json.loads(manifest.read_text(encoding='utf-8'))
        if (not report.get('public_verified') or report.get('username') != handle
                or report.get('start_utc') != datetime.fromtimestamp(start, timezone.utc).isoformat()
                or report.get('end_exclusive_utc') != datetime.fromtimestamp(end, timezone.utc).isoformat()):
            parser.error('Inventory public identity not verified')
    else:
        report = inventory(handle, profile, manifest, start, end, pace=args.pace,
                           max_rounds=args.max_rounds, patience=args.patience)
    if not args.collect:
        return 0 if report.get('status') == 'date_boundary_observed' else 2
    state_path = folder/'collection.json'
    state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {'posts':{}}
    complete = SOURCE_EXHAUSTED
    selection = report['posts'][:args.max_posts] if args.max_posts else report['posts']
    state.update(status='running', job_id=args.job_id)
    state.pop('stop_reason', None)
    save(state_path, state)
    # The browser can close on its own mid-post; a crash should cost one post, not the campaign.
    def run_campaign():
        with ExitStack() as stack:
            context = stack.enter_context(open_browser('camoufox', profile))
    
            def restart():
                nonlocal context, since_restart
                stack.close()
                # The dead instance holds the profile lock for a moment; relaunching too soon fails.
                for _ in range(30):
                    if not busy(profile):
                        break
                    time.sleep(2)
                time.sleep(3)
                context = stack.enter_context(open_browser('camoufox', profile))
                since_restart = 0
                print('browser riavviato', flush=True)
    
            visited = 0
            since_restart = 0
            faults = 0
            for index, post in enumerate(selection, 1):
                code = post['shortcode']
                prior = state['posts'].get(code, {})
                unchecked = 0
                if prior.get('attribution_guard_version') == 1:
                    db = sqlite3.connect(data/'comments.sqlite3')
                    unchecked = db.execute('SELECT COUNT(*) FROM comments c LEFT JOIN verified_comment_sources v ON v.comment_id=c.comment_id AND v.media_id=c.media_id WHERE c.media_id=? AND v.comment_id IS NULL',(post['media_id'],)).fetchone()[0]
                    db.close()
                # reply_seed_unavailable means the page never offered the replies query. Retrying it
                # every round has not changed the outcome, so it counts as done and stays visible as
                # partial in the report, instead of starving the posts never visited at all.
                finito = (prior.get('stop_reason') in complete
                          or prior.get('stop_reason') == 'reply_seed_unavailable'
                          or (prior.get('stop_reason') == 'no_new_comments' and prior.get('declared_comment_count') == 0))
                if prior.get('attribution_guard_version') == 1 and finito:
                    if unchecked == 0:
                        continue
                print(f'POST {index}/{len(selection)}: {code}', flush=True)
                visited += 1
                if since_restart >= 3:
                    # A long lived browser is the thing that gets killed first under memory pressure,
                    # and on 16 GB three posts is where camoufox starts to hang instead of answering.
                    restart()
                since_restart += 1
                for attempt in (1, 2):
                    result = collect(Options(post['url'], 'camoufox', profile, data, target=100000,
                        seconds=args.seconds, max_requests=150, pace=args.pace, resume=(prior.get('attribution_guard_version') == 1 and unchecked == 0) or attempt == 2, open_comments=True,
                        scroll=True, replay_graph=True, expand_replies=True, replay_replies=True, stage='profile_history', job_id=args.job_id), browser_context=context)
                    if (result['stop_reason'] not in BROWSER_FAULT or attempt == 2
                            or result.get('challenges', 0)
                            or any(result.get(f'status_{s}', 0) for s in (401, 403, 429))):
                        break
                    restart()
                state['posts'][code] = result
                save(state_path, state)
                reason = result['stop_reason']
                # Un browser che muore costa un post. Tre di fila non sono piu' un incidente:
                # e' la sessione o la macchina, e continuare brucerebbe l'inventario a vuoto.
                faults = faults + 1 if reason in BROWSER_FAULT else 0
                tolerated = complete | BROWSER_FAULT | {'time_budget', 'request_budget',
                    'target_reached', 'reply_seed_unavailable', 'no_new_comments'}
                if (result.get('challenges',0) or any(result.get(f'status_{s}',0) for s in (401,403,429))
                        or reason not in tolerated or faults >= 3):
                    state.update(status='stopped', stop_reason=reason)
                    save(state_path, state)
                    print(f'Campaign stopped: {reason}', flush=True)
                    break
                if reason in BROWSER_FAULT:
                    # Il post successivo non eredita l'istanza che ha appena fallito.
                    restart()
                time.sleep(10)
            else:
                state['status'] = 'all_inventoried_posts_visited'
                save(state_path, state)
    
        partial = (report.get('status') != 'date_boundary_observed' or state.get('status') == 'stopped'
                   or any(state['posts'].get(p['shortcode'], {}).get('stop_reason') not in complete for p in selection))
        return 2 if partial else 0

    try:
        return run_campaign()
    except BaseException as exc:
        state.update(status='interrupted' if isinstance(exc, KeyboardInterrupt) else 'error',
                     stop_reason=type(exc).__name__)
        save(state_path, state)
        raise



if __name__ == '__main__':
    raise SystemExit(main())
