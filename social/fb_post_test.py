#!/usr/bin/env python3
"""Offline tests for social/fb_post.py with a fake Facebook page (no network: the Graph API call and urlopen are replaced).

usage: python3 social/fb_post_test.py      exit 0 = all passed

What they pin down (2026-12-01, the repeat-cycle fix):
  * bank posts older than the newest 60 page posts still count as posted (the old poster read only 60 and started round 2);
  * the feed is read page by page, at most FEED_MAX posts; past that the poster posts nothing (feed_over_limit);
  * every slot posted (or held) -> nothing is posted, ever (no second round);
  * a held post ("skip") is never posted, also not by --slot, unless --force; the 9-hour gap; dry runs never post;
  * the real bank: the poster's "already posted" key is the lint's key, and every opening is unique.
"""
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'bank'))
import fb_post  # noqa: E402
import render  # noqa: E402

PAGE = '999'
NOW = dt.datetime.now(dt.timezone.utc)


def ts(hours_ago):
    return (NOW - dt.timedelta(hours=hours_ago)).strftime('%Y-%m-%dT%H:%M:%S+0000')


class FakePage:
    """The Graph API for one page: /me/accounts, /{page}/posts with cursor paging, /{page}/photos."""

    def __init__(self, posts):
        self.posts = posts          # newest first: [{'id', 'message', 'created_time'}]
        self.gets = 0
        self.published = []

    def call(self, method, path, token, params=None, files=None, secrets=()):
        params = dict(params or {})
        if method == 'GET' and path == '/me/accounts':
            return {'data': [{'id': PAGE, 'name': 'Test page', 'access_token': 'PAGE-TOKEN'}]}
        if method == 'GET' and path == f'/{PAGE}/posts':
            self.gets += 1
            start = int(params.get('after') or 0)
            n = int(params.get('limit', 25))
            chunk = self.posts[start:start + n]
            res = {'data': chunk}
            if start + n < len(self.posts):
                res['paging'] = {'cursors': {'after': str(start + n)}, 'next': f'https://graph.example/next?after={start + n}'}
            return res
        if method == 'POST' and path == f'/{PAGE}/photos':
            pid = f'{PAGE}_{len(self.published) + 1}'
            self.published.append(params['message'])
            self.posts.insert(0, {'id': pid, 'message': params['message'], 'created_time': ts(0)})
            return {'id': 'photo', 'post_id': pid}
        raise AssertionError(f'unexpected call {method} {path}')


def no_network(*a, **k):
    raise AssertionError('network access in an offline test')


def make_bank(tmp, n=5, skip=()):
    img = os.path.join(tmp, 'card.png')
    with open(img, 'wb') as fh:
        fh.write(b'\x89PNG\r\n\x1a\n' + b'0' * 64)
    posts = [{'id': f't-{i}', 'slot': i, 'kind': 'tip', 'image': img,
              'message': f'Bank post number {i:02d}: a message long enough to have a sixty character opening. https://ailabpro.co'}
             for i in range(1, n + 1)]
    for p in posts:
        if p['slot'] in skip:
            p['skip'], p['skip_note'] = True, 'test hold'
    path = os.path.join(tmp, 'posts.json')
    with open(path, 'w') as fh:
        json.dump({'posts': posts}, fh)
    return path, posts


def filler(n, start_hours=10):
    """n unrelated page posts, newest first, the newest start_hours old."""
    return [{'id': f'{PAGE}_f{i}', 'message': f'Some other page post {i}, written by hand on the page.',
             'created_time': ts(start_hours + i)} for i in range(n)]


def run(page, bank_path, argv, feed_max=None):
    envs = ('META_ACCESS_TOKEN', 'META_PRO_PAGE_ID', 'SOCIAL_FB_DRY_RUN')
    saved = (fb_post.call, fb_post.BANK, fb_post.FEED_MAX, urllib.request.urlopen) + tuple(os.environ.get(k) for k in envs)
    fb_post.call, fb_post.BANK = page.call, bank_path
    if feed_max:
        fb_post.FEED_MAX = feed_max
    urllib.request.urlopen = no_network
    os.environ['META_ACCESS_TOKEN'] = 'TEST-TOKEN'   # set, so the local .env fallback is never read
    os.environ['META_PRO_PAGE_ID'] = PAGE
    os.environ.pop('SOCIAL_FB_DRY_RUN', None)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            rc = fb_post.main(argv)
    finally:
        fb_post.call, fb_post.BANK, fb_post.FEED_MAX, urllib.request.urlopen = saved[:4]
        for k, v in zip(envs, saved[4:]):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return rc, out.getvalue()


FAILS = []


def check(name, cond, detail=''):
    if not cond:
        FAILS.append(name)
        print(f'FAIL {name} {detail}')


def as_posted(p, hours):
    return {'id': f'{PAGE}_b{p["slot"]}', 'message': p['message'], 'created_time': ts(hours)}


def main():
    with tempfile.TemporaryDirectory() as tmp:
        # 1. the repeat-cycle regression: slots 1-3 were posted long ago, 200 page posts since then
        bank, posts = make_bank(tmp)
        page = FakePage(filler(200) + [as_posted(p, 300 + p['slot']) for p in reversed(posts[:3])])
        rc, out = run(page, bank, [])
        check('old posts still count as posted', rc == 0 and page.published == [posts[3]['message']], out)
        check('feed read page by page', page.gets == 3, f'gets={page.gets}')

        # 2. every slot posted, spread over a long feed: nothing is posted (no second round)
        bank, posts = make_bank(tmp)
        page = FakePage(filler(70) + [as_posted(p, 100 + p['slot'] * 30) for p in reversed(posts)] + filler(120, 400))
        rc, out = run(page, bank, [])
        check('bank exhausted posts nothing', rc == 0 and not page.published and 'reason=bank_empty' in out, out)
        rc, out = run(page, bank, ['--force'])
        check('bank exhausted posts nothing, also with --force', rc == 0 and not page.published, out)

        # 3. held posts: skipped by the queue, refused by --slot without --force
        bank, posts = make_bank(tmp, skip=(1,))
        page = FakePage(filler(5))
        rc, out = run(page, bank, [])
        check('held slot skipped by the queue', page.published == [posts[1]['message']], out)
        page = FakePage(filler(5))
        rc, out = run(page, bank, ['--slot', '1'])
        check('held slot refused by --slot', rc == 0 and not page.published and 'slot_skipped' in out, out)
        page = FakePage(filler(5))
        rc, out = run(page, bank, ['--slot', '1', '--force'])
        check('held slot posted with --slot --force', page.published == [posts[0]['message']], out)

        # 4. every slot either posted or held: nothing
        bank, posts = make_bank(tmp, skip=(4, 5))
        page = FakePage([as_posted(p, 20 + p['slot']) for p in reversed(posts[:3])])
        rc, out = run(page, bank, [])
        check('posted + held = nothing to post', not page.published and 'bank_empty' in out, out)

        # 5. the 9-hour gap, and dry runs
        bank, posts = make_bank(tmp)
        page = FakePage(filler(3, start_hours=2))
        rc, out = run(page, bank, [])
        check('waits for the 9-hour gap', not page.published and 'action=wait' in out, out)
        page = FakePage(filler(3))
        rc, out = run(page, bank, ['--dry-run'])
        check('dry run never posts', not page.published and 'would_post slot=1' in out, out)
        rc, out = run(page, bank, ['--status'])
        check('--status alone never posts', not page.published and 'feed read: 3 posts' in out, out)

        # 6. a page with more posts than FEED_MAX: the start of the feed can't be read, so nothing is posted
        bank, posts = make_bank(tmp)
        page = FakePage(filler(450) + [as_posted(p, 900) for p in reversed(posts[:1])])
        rc, out = run(page, bank, [], feed_max=300)
        check('feed over FEED_MAX posts nothing', rc == 0 and not page.published and 'feed_over_limit' in out, out)
        check('feed reading stops at FEED_MAX', page.gets == 3, f'gets={page.gets}')
        rc, out = run(page, bank, ['--force'], feed_max=300)
        check('--force overrides feed_over_limit', len(page.published) == 1, out)

        # 7. whitespace on the page (Facebook may collapse it) still matches
        bank, posts = make_bank(tmp, n=2)
        page = FakePage([{'id': 'x', 'message': posts[0]['message'].replace(' ', '  ', 3), 'created_time': ts(20)}])
        rc, out = run(page, bank, [])
        check('whitespace-insensitive match', page.published == [posts[1]['message']], out)

    # 8. the real bank: the poster and the lint use the same key; openings are unique and not retired ones
    real = fb_post.load_bank()
    keys = [fb_post.key(p['message']) for p in real]
    check('poster key == lint key', all(fb_post.key(p['message']) == render.key(p['message']) for p in real))
    check('real bank openings unique', len(set(keys)) == len(keys))
    check('real bank: no retired opening', not set(keys) & set(render.retired_keys()))
    check('real bank: 60 slots', [p['slot'] for p in real] == list(range(1, 61)))

    print(f'fb_post_test: {"all passed" if not FAILS else str(len(FAILS)) + " failed"}')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
