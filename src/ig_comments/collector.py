from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse
import hashlib
import json
import re
import time
import uuid

from .browser import open_browser
from .models import redact, target_url, utcnow
from .normalize import normalize
from .pagination import jsonish, relevant, rest_stream, next_state, with_cursor
from .facts import instagram_comment_count, media_facts
from .graph import EXPAND_REPLIES, IN_PAGE_FETCH, body_with_cursor, page_state, parse_body, replay_headers, seed_from, signature, resume_state
from .shapes import connections, outline, carries_media
from .storage import Store
from .replies import ReplyPager, ReplyError, reply_seed_from
from .attribution import embedded_comments, request_matches


@dataclass
class Options:
    url: str
    engine: str
    profile: Path
    data: Path
    target: int = 100
    seconds: int = 600
    max_requests: int = 100
    pace: float = 10
    paginate: bool = False
    resume: bool = False
    expected_count: int | None = None
    stage: str = "test"
    open_comments: bool = False
    scroll: bool = False
    replay_graph: bool = False
    expand_replies: bool = False
    replay_replies: bool = False
    job_id: str | None = None


SCROLL_COMMENTS = """
async () => {
  const find = () => document.querySelector('svg[aria-label="Loading..."], [aria-label="Loading..."], [role=progressbar]');
  const count = () => document.querySelectorAll('time').length;
  const pause = (ms) => new Promise(r => setTimeout(r, ms));
  const loader = find();
  if (!loader) {
    const boxes = [...document.querySelectorAll('div')].filter(d => d.scrollHeight > d.clientHeight + 100);
    for (const box of boxes) box.scrollTop = box.scrollHeight;
    window.scrollTo(0, document.body.scrollHeight);
    return {ok: boxes.length > 0, loader: false, times: count()};
  }
  // The observer fires on entering the viewport, so leave it and come back each round.
  loader.scrollIntoView({block: 'center', behavior: 'instant'});
  await pause(250);
  window.scrollBy(0, -700);
  await pause(250);
  const again = find();
  if (again) again.scrollIntoView({block: 'center', behavior: 'instant'});
  return {ok: true, loader: true, times: count()};
}
"""


def challenge(payload):
    if not isinstance(payload, dict):
        return False
    return bool(payload.get("challenge") or payload.get("checkpoint_url") or
                any(word in str(payload.get("message", "")).lower()
                    for word in ("challenge_required", "checkpoint_required", "login_required", "feedback_required")))


def collect(opt, browser_context=None):
    url, code, media = target_url(opt.url)
    store = Store(opt.data / "comments.sqlite3")
    run_id = uuid.uuid4().hex
    report_dir = opt.data / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    log = (report_dir / f"{run_id}.jsonl").open("w", encoding="utf-8")
    started = time.monotonic()
    baseline = store.count(media)
    metrics = dict(job_id=opt.job_id, run_id=run_id, media_id=media, post_id=code, engine=opt.engine,
                   attribution_guard_version=1,
                   stage=opt.stage, started_at=utcnow(), target=opt.target,
                   relevant_requests=0, collector_requests=0, response_body_bytes=0,
                   status_401=0, status_403=0, status_429=0, challenges=0,
                   parse_errors=0, collection_errors=0, normalized_rows=0,
                   initial_comments=baseline, observed_comment_count=None,
                   expected_count=opt.expected_count, stop_reason="time_budget",
                   observed_shapes=[], comment_outline=[], page_attributed_rows=0,
                   media_facts=None, scrolls=0, replayed_pages=0, replayed_rows=0,
                   replies_expanded=0, reply_threads_skipped=0, graphql_resume_used=False,
                   graph_top_level_exhausted=False, reply_pages_replayed=0, stop_detail=None)
    reply_pager = ReplyPager(store, media, resume=opt.resume)
    queue = deque()
    stopped = None
    page = None
    ui_top_level_stalled = False
    verified_bootstrap_seen = set()
    seed = None
    state = None
    stream = None
    attempted = set()
    last_request = started
    stagnant = 0
    seen_blobs = set()
    seen_comment_ids = set()
    last_scroll = started
    scroll_stagnant = 0
    last_scroll_count = (0, 0)
    graph_seed = None
    graph_state = None
    graph_tried = set()
    graph_restart = True
    graph_finished = False
    awaiting_replay = False
    last_reply_click = started

    def event(kind, **fields):
        log.write(json.dumps(dict(at=utcnow(), event=kind, **fields)) + "\n")
        log.flush()

    def received(response):
        nonlocal stopped
        if not relevant(response.url):
            return
        metrics["relevant_requests"] += 1
        if len(queue) >= 200:
            stopped = "response_queue_limit"
        else:
            queue.append(response)

    def ingest(response, method, from_replay=False, on_media=False):
        nonlocal stopped, seed, state, stream, stagnant, graph_seed, graph_state, awaiting_replay, graph_restart, graph_finished
        status = response.status
        path = urlparse(response.url).path
        event("response", path=path, method=method, status=status, source="collector" if from_replay else "browser")
        if status in (401, 403, 429):
            metrics[f"status_{status}"] += 1
            stopped = f"http_{status}"
            return
        if status >= 400:
            stopped = f"http_{status}"
            return
        if any(x in response.url for x in ("/challenge/", "/checkpoint/", "/accounts/login")):
            metrics["challenges"] += 1
            stopped = "login_or_challenge"
            return
        headers = response.headers
        if not jsonish(headers.get("content-type", "")):
            if from_replay:
                stopped = "unexpected_content_type"
            return
        try:
            if int(headers.get("content-length", "0")) > 16_000_000:
                stopped = "response_too_large"
                return
            body = response.body()
            metrics["response_body_bytes"] += len(body)
            if len(body) > 16_000_000:
                stopped = "response_too_large"
                return
            payload = parse_body(body.decode("utf-8", "replace"))
            if payload is None:
                raise ValueError("corpo non interpretabile come JSON")
        except Exception as exc:
            metrics["parse_errors"] += 1
            event("parse_error", error_type=type(exc).__name__, error_message=redact(exc))
            if from_replay:
                stopped = "invalid_response"
            return
        if challenge(payload):
            metrics["challenges"] += 1
            stopped = "challenge"
            return
        observed_seed = seed_from(response.request, media) if method == "POST" else None
        observed_child = reply_seed_from(response.request, media) if method == "POST" else None
        if (observed_seed or observed_child) and isinstance(payload, dict) and (payload.get("error") or payload.get("errors")):
            stopped = "graphql_error"
            event("graphql_error")
            return
        matched = rest_stream(response.url, method, media)
        # Further comment pages answer the page we opened and name no media either.
        rows, cursors, count = normalize(payload, code, media, trusted_rest=bool(matched),
                                         trusted_page=on_media and request_matches(response.request, media),
                                         trusted_parent=observed_child["parent"] if observed_child else None)
        if observed_child and opt.replay_replies and on_media:
            try:
                reply_pager.observe(observed_child, payload, rows)
            except ReplyError as exc:
                if str(exc) == "reply_parent_not_collected":
                    # The page can open a thread before its parent is saved, typically on load.
                    # Dropping this payload keeps attribution honest without ending the run.
                    metrics["reply_threads_skipped"] += 1
                    event("reply_thread_skipped", reason=str(exc), parent=observed_child["parent"])
                    return
                stopped = str(exc)
                return
        if rows and not matched and on_media:
            metrics["page_attributed_rows"] += len(rows)
        if not matched and (rows or cursors):
            # Keep the query the browser made, and the cursor the server answered with.
            new_graph_seed = graph_seed is None and observed_seed is not None
            if new_graph_seed:
                graph_seed = observed_seed
                if graph_seed:
                    event("graph_seed", friendly_name=graph_seed.get("friendly_name"),
                          doc_id=graph_seed.get("doc_id"))
            fresh = page_state(cursors)
            # Opening a reply may refresh the top-level UI list. A completed chain
            # stays completed for this run instead of restarting during reply work.
            if fresh and observed_seed and not graph_finished:
                graph_state = fresh
                if new_graph_seed and opt.resume:
                    restored = resume_state(store.checkpoint(media, "graphql-pagination"), graph_seed)
                    if restored is not None:
                        graph_state = restored
                        graph_restart = False
                        metrics["graphql_resume_used"] = True
                graph_finished = bool(graph_state.get("exhausted"))
        if awaiting_replay and observed_seed:
            metrics["replayed_rows"] += len(rows)
            awaiting_replay = False
            if page_state(cursors) is None:
                stopped = "unsupported_graphql_response"
        if not rows:
            # A payload the parser cannot read: keep its key names so the shape can be taught.
            for name in connections(payload):
                if name not in metrics["observed_shapes"] and len(metrics["observed_shapes"]) < 60:
                    metrics["observed_shapes"].append(name)
        if count is not None:
            metrics["observed_comment_count"] = count
        metrics["normalized_rows"] += len(rows)
        seen_comment_ids.update(row.comment_id for row in rows)
        checkpoint = next_state(payload) if matched else None
        if matched and not isinstance(payload.get("comments"), list):
            if from_replay:
                stopped = "unsupported_response_schema"
            return
        before = store.count(media)
        saved = store.checkpoint(media, matched) if matched and seed is None and opt.resume else None
        if matched and seed is None:
            # Credentials stay only in memory; replay uses fresh observed headers.
            allow = {"x-ig-app-id", "x-csrftoken", "x-asbd-id", "x-requested-with", "accept", "referer"}
            fresh_headers = {k: v for k, v in response.request.all_headers().items() if k.lower() in allow}
            seed = (response.url, fresh_headers)
            stream = matched
            state = saved if saved is not None else checkpoint
        elif matched:
            state = checkpoint
        graph_checkpoint = dict(graph_state, signature=signature(graph_seed)) if observed_seed and graph_seed and graph_state else None
        if not (observed_child and opt.replay_replies and on_media):
            store.save(rows, media, matched or ("graphql-pagination" if graph_checkpoint else "graphql-observed"),
                       state if matched else graph_checkpoint or ({"cursors": cursors} if cursors else None))
        if from_replay:
            stagnant = stagnant + 1 if store.count(media) == before else 0
            if stagnant >= 3:
                stopped = "no_new_comments"
        event("parsed", rows=len(rows), cursor_available=bool(checkpoint or cursors), matched_rest=bool(matched))

    def absorb(payload, on_media, verified=False):
        """The first page of comments ships inside the page, not as a network response."""
        nonlocal stopped
        if challenge(payload):
            metrics["challenges"] += 1
            stopped = "challenge"
            return
        # The bootstrap names no media: these rows are attributed by the URL still open.
        if metrics["media_facts"] is None:
            facts = media_facts(payload, code)
            if facts:
                store.save_media(facts)
                reachable = instagram_comment_count(facts)
                metrics["media_facts"] = dict(comment_count=facts.get("comment_count"),
                                              fb_comment_count=facts.get("fb_comment_count"),
                                              instagram_comment_count=reachable,
                                              like_count=facts.get("like_count"),
                                              taken_at=facts.get("taken_at"),
                                              owner_username=facts.get("owner_username"),
                                              caption_chars=len(facts.get("caption") or ""))
                metrics["declared_comment_count"] = facts.get("comment_count")
                # Coverage is measured against what this surface can serve, not against the
                # declared total, which also counts the cross posted Facebook comments.
                if reachable is not None:
                    metrics["observed_comment_count"] = reachable
        rows, cursors, _ = normalize(payload, code, media, trusted_page=on_media and verified)
        if not rows:
            for name in connections(payload):
                if name not in metrics["observed_shapes"] and len(metrics["observed_shapes"]) < 60:
                    metrics["observed_shapes"].append(name)
            for entry in outline(payload):
                entry["media_identified_in_payload"] = carries_media(payload, code, media)
                if entry not in metrics["comment_outline"] and len(metrics["comment_outline"]) < 8:
                    metrics["comment_outline"].append(entry)
            return
        metrics["normalized_rows"] += len(rows)
        seen_comment_ids.update(row.comment_id for row in rows)
        metrics["page_attributed_rows"] += len(rows)
        store.save(rows, media, "page-embedded", {"cursors": cursors} if cursors else None)
        event("parsed", rows=len(rows), cursor_available=bool(cursors), matched_rest=False,
              source="page", attribution="open_url")

    def read_page_data(page):
        # Clicking through to another post changes the URL: stop trusting the page then.
        on_media = f"/{code}/" in page.url
        try:
            blobs = page.locator('script[type="application/json"]').evaluate_all(
                "nodes => nodes.slice(0,100).map(n => n.textContent).filter(t => t.length < 16000000)")
        except Exception:
            # A client-side navigation destroys the execution context; retry on the next tick.
            return
        parsed_blobs = []
        for blob in blobs:
            try:
                parsed_blobs.append(json.loads(blob))
            except (ValueError, TypeError):
                continue
        for key, verified_payload in embedded_comments(parsed_blobs, media):
            digest = hashlib.sha256(json.dumps(verified_payload,sort_keys=True).encode()).hexdigest()
            if (key,digest) not in verified_bootstrap_seen:
                verified_bootstrap_seen.add((key,digest))
                absorb(verified_payload,on_media,verified=True)
        for blob in blobs:
            digest = hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()
            if digest in seen_blobs:
                continue
            seen_blobs.add(digest)
            try:
                payload = json.loads(blob)
            except (ValueError, TypeError):
                continue
            absorb(payload, on_media)

    try:
        with (nullcontext(browser_context) if browser_context is not None else open_browser(opt.engine, opt.profile)) as context:
            context.set_default_timeout(30_000)
            page = context.new_page()
            page.on("response", received)
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            if opt.open_comments:
                # Click only a read/navigation control, never type or submit.
                for control in (
                    page.get_by_text(re.compile(r"^(View all [\d,.]+ comments|Visualizza tutti.*commenti)$", re.I)).first,
                    page.get_by_role("button", name=re.compile(r"^(Comments|Commenti|Comment|Commenta)$", re.I)).first,
                ):
                    try:
                        control.click(timeout=2000)
                        event("comments_control_opened")
                        break
                    except Exception:
                        continue
            print("Browser aperto. Scorrimento automatico " + ("attivo" if opt.scroll else "disattivato") + ". Ctrl+C per salvare e fermare.")
            while time.monotonic() - started < opt.seconds:
                if page.is_closed():
                    stopped = "browser_closed"
                    break
                if any(x in page.url for x in ("/challenge", "/checkpoint", "/accounts/login")):
                    metrics["challenges"] += 1
                    stopped = "login_or_challenge"
                on_media = f"/{code}/" in page.url
                while queue and not stopped:
                    r = queue.popleft()
                    ingest(r, r.request.method, on_media=on_media)
                if not stopped:
                    read_page_data(page)
                if stopped:
                    break
                if (metrics.get("media_facts") and metrics["media_facts"].get("comment_count") == 0
                        and store.count(media) == 0):
                    stopped = "observed_zero_comments"
                    break
                if store.count(media) >= opt.target:
                    stopped = "target_reached"
                    break
                instagram_count = instagram_comment_count(metrics.get("media_facts"))
                if (opt.stage == "profile_history" and instagram_count
                        and len(seen_comment_ids) == instagram_count
                        and store.coverage(media)["known_missing_replies"] == 0):
                    stopped = "observed_count_reached"
                    break
                if metrics["relevant_requests"] >= opt.max_requests:
                    stopped = "request_budget"
                    break
                # Once the replay has a seed and a cursor it drives alone: two engines repeat pages.
                scrolling = opt.scroll and not ui_top_level_stalled and not (opt.replay_graph and graph_seed and graph_state)
                if scrolling and time.monotonic() - last_scroll >= opt.pace:
                    # A page of comments answers a whole pace later, so compare with the previous round.
                    # Rows read, not rows new: a resumed run re-reads known comments before reaching new ones.
                    current = (metrics["normalized_rows"], store.count(media))
                    if metrics["scrolls"] > 0:
                        scroll_stagnant = scroll_stagnant + 1 if current == last_scroll_count else 0
                        if scroll_stagnant >= 4:
                            if opt.expand_replies:
                                ui_top_level_stalled = True
                                metrics["ui_top_level_stalled"] = True
                            else:
                                stopped = "no_new_comments"
                                break
                    last_scroll_count = current
                    try:
                        outcome = page.evaluate(SCROLL_COMMENTS)
                    except Exception as exc:
                        event("scroll_error", error_type=type(exc).__name__, error_message=redact(exc))
                        outcome = {"ok": False, "loader": False, "times": None}
                    metrics["scrolls"] += 1
                    last_scroll = time.monotonic()
                    event("scroll", ok=bool(outcome.get("ok")), loader=outcome.get("loader"),
                          times=outcome.get("times"), rows=current[0], comments=current[1])
                top_level_done = bool(ui_top_level_stalled or graph_finished or (opt.replay_graph and graph_state and graph_state.get("exhausted")))
                if opt.replay_replies and reply_pager.seed and (top_level_done or not opt.replay_graph):
                    try:
                        job = reply_pager.next_job()
                    except ReplyError as exc:
                        stopped = str(exc)
                        break
                    if job is None and reply_pager.pending is None:
                        stopped = "observed_reply_threads_exhausted"
                        break
                    if job and time.monotonic() - max(last_request, last_reply_click) >= opt.pace:
                        bound, cursor = job
                        reply_pager.sent(bound, cursor)
                        metrics["collector_requests"] += 1
                        metrics["reply_pages_replayed"] += 1
                        try:
                            status = page.evaluate(IN_PAGE_FETCH, {"url": bound["url"],
                                "body": body_with_cursor(bound, cursor), "headers": replay_headers(bound)})
                        except Exception as exc:
                            event("reply_replay_error", error_type=type(exc).__name__, error_message=redact(exc))
                            metrics["stop_detail"] = redact(exc)
                            stopped = "reply_replay_error"
                            break
                        last_request = time.monotonic()
                        event("reply_replay", status=status, page=metrics["reply_pages_replayed"])
                        if status >= 400:
                            if status in (401,403,429): metrics[f"status_{status}"] += 1
                            stopped = f"http_{status}"
                            break
                    page.wait_for_timeout(250)
                    continue
                if opt.expand_replies and (top_level_done or not opt.replay_graph):
                    if time.monotonic() - max(last_reply_click, last_request) >= opt.pace:
                        # A read control: it opens a thread, it never writes.
                        label = page.evaluate(EXPAND_REPLIES)
                        last_reply_click = time.monotonic()
                        if label:
                            metrics["replies_expanded"] += 1
                            event("expand_replies", label=label)
                            continue
                        if top_level_done:
                            stopped = "reply_seed_unavailable" if opt.replay_replies and store.reply_parents(media) else "observed_controls_exhausted"
                            break
                if top_level_done and not opt.expand_replies:
                    stopped = "observed_top_level_exhausted"
                    break
                if opt.replay_graph and graph_seed and graph_state and not stopped and not top_level_done:
                    # Walk the chain from its first page: joining it midway ends on a repeat.
                    cursor = None if graph_restart else graph_state.get("cursor")
                    if cursor in graph_tried:
                        stopped = "repeated_cursor"
                        break
                    if time.monotonic() - last_request >= opt.pace:
                        graph_restart = False
                        graph_tried.add(cursor)
                        metrics["collector_requests"] += 1
                        metrics["replayed_pages"] += 1
                        try:
                            status = page.evaluate(IN_PAGE_FETCH, {
                                "url": graph_seed["url"],
                                "body": body_with_cursor(graph_seed, cursor),
                                "headers": replay_headers(graph_seed)})
                        except Exception as exc:
                            event("replay_error", error_type=type(exc).__name__, error_message=redact(exc))
                            metrics["stop_detail"] = redact(exc)
                            stopped = "replay_error"
                            break
                        awaiting_replay = True
                        event("replay", status=status, page=metrics["replayed_pages"])
                        if status in (401, 403, 429):
                            metrics[f"status_{status}"] += 1
                            stopped = f"http_{status}"
                            break
                        if status >= 400:
                            stopped = f"http_{status}"
                            break
                        # The page made the request, so the normal listener ingests the answer.
                        last_request = time.monotonic()
                if opt.paginate and seed and state:
                    if state.get("exhausted"):
                        stopped = "observed_stream_exhausted"
                        break
                    key = (state.get("param"), state.get("cursor"))
                    if key in attempted:
                        stopped = "repeated_cursor"
                        break
                    if time.monotonic() - last_request >= opt.pace:
                        attempted.add(key)
                        metrics["collector_requests"] += 1
                        metrics["relevant_requests"] += 1
                        r = context.request.get(with_cursor(seed[0], state), headers=seed[1],
                                                timeout=30_000, max_redirects=0, max_retries=0)
                        try:
                            if 300 <= r.status < 400:
                                stopped = "redirect_requires_review"
                            else:
                                ingest(r, "GET", from_replay=True)
                        finally:
                            r.dispose()
                        last_request = time.monotonic()
                page.wait_for_timeout(250)
            page.remove_listener("response", received)
    except KeyboardInterrupt:
        stopped = "interrupted"
    except Exception as exc:
        metrics["collection_errors"] += 1
        stopped = "collection_error"
        # Exceptions may contain URLs with tokens: the message goes in redacted.
        event("error", error_type=type(exc).__name__, error_message=redact(exc))
        metrics["stop_detail"] = redact(exc)
        print(f"Raccolta fermata ({type(exc).__name__}). Verifica installazione browser/sessione; vedi report.")
    finally:
        if browser_context is not None and page is not None:
            try:
                page.close()
            except Exception:
                pass
        metrics["stop_reason"] = stopped or "time_budget"
        metrics["elapsed_seconds"] = round(time.monotonic() - started, 2)
        metrics["total_unique_comments"] = store.count(media)
        metrics["new_unique_comments"] = metrics["total_unique_comments"] - baseline
        expected = opt.expected_count if opt.expected_count is not None else instagram_comment_count(metrics.get("media_facts"))
        metrics["coverage_basis"] = "manual_expected_count" if opt.expected_count is not None else "known_instagram_count" if expected is not None else "unknown"
        metrics["coverage_ratio"] = metrics["total_unique_comments"] / expected if expected else None
        metrics["pagination_adapter_observed"] = seed is not None
        metrics["graphql_adapter_observed"] = graph_seed is not None
        metrics["graph_top_level_exhausted"] = bool(graph_state and graph_state.get("exhausted"))
        metrics["coverage_details"] = store.coverage(media)
        metrics["reply_pagination"] = reply_pager.stats()
        metrics["field_coverage"] = store.field_coverage(media)
        metrics["observed_unique_comments"] = len(seen_comment_ids)
        minutes = max(time.monotonic() - started, 0.001) / 60
        metrics["comments_per_minute"] = round(len(seen_comment_ids) / minutes, 2)
        metrics["new_comments_per_minute"] = round(metrics["new_unique_comments"] / minutes, 2)
        metrics["requests_per_minute"] = round(metrics["relevant_requests"] / minutes, 2)
        metrics["completeness"] = "not_verified"
        metrics["finished_at"] = utcnow()
        store.run(run_id, media, metrics)
        (report_dir / f"{run_id}.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
        store.close()
        log.close()
    print(json.dumps(metrics, indent=2))
    print(f"Report: {report_dir / (run_id + '.json')}")
    return metrics
