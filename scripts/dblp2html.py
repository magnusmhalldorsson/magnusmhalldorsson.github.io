#!/usr/bin/env python3
"""Generate publications.html from a DBLP author record.

Standard library only.

    python3 scripts/dblp2html.py
    python3 scripts/dblp2html.py --pid h/MMHalldorsson -o publications.html

DBLP is the source of truth: it already carries consistent, accented author
names and per-paper DBLP keys, so there is no local .bib file to keep in
sync and no author-name matching to get wrong. Entries are grouped by year,
newest first.

Every arXiv preprint DBLP lists (journal "CoRR", publtype "informal") is
matched to its published counterpart by normalized title. When a match is
found, the arXiv link is attached to the published entry instead of listed
as a separate row. An unmatched preprint (no venue publication yet) is kept
as its own entry, linked straight to arXiv.

Also rewrites the "Selected recent papers" block in index.html, between the
`<!-- BEGIN:selected-papers -->` / `<!-- END:selected-papers -->` markers.
Selection rule (2026-08-30, revised 2026-08-30): candidates are papers from
the last ~24 months — approximated as the current calendar year and the two
before it, since DBLP only carries a year (no month) for most venue papers,
so an exact rolling 24-month cutoff isn't computable from this data. Ranked
by recency first, then by venue preference (STOC, SODA, PODC, ICALP, ESA,
everything else) as a tiebreaker, and capped at the top 5. The window and
ranking both move with the clock, so this needs no yearly edit.

Re-run this instead of hand-editing publications.html or the selected-papers
block in index.html.
"""

import argparse
import datetime
import html
import re
import sys
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

DBLP_XML = 'https://dblp.org/pid/%s.xml'

PUB_TYPES = {'article', 'inproceedings', 'incollection'}

VENUE_PREFERENCE = ['STOC', 'SODA', 'PODC', 'ICALP', 'ESA']
SELECTED_WINDOW_YEARS = 2   # candidate pool: this year and this many before it
SELECTED_MAX = 6

# The "Unreviewed reports" section on the homepage sits OUTSIDE these markers and is
# maintained by hand: DBLP does not index Hexagon or HAL deposits, so this script will
# never produce those entries and must never be allowed to own that section.
INDEX_START = '<!-- BEGIN:selected-papers -->'
INDEX_END = '<!-- END:selected-papers -->'


def norm_title(t):
    t = unicodedata.normalize('NFKD', t or '').encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]', '', t.lower())


def arxiv_id_of(pub):
    for ee in pub.findall('ee'):
        m = re.search(r'arXiv\.(\S+)$', ee.text or '')
        if m:
            return m.group(1)
    vol = pub.findtext('volume', '')
    m = re.match(r'abs/(\S+)', vol)
    return m.group(1) if m else None


def doi_url_of(pub):
    for ee in pub.findall('ee'):
        url = ee.text or ''
        if 'arXiv' not in url:
            return url
    return ''


# The date sits after the [v1] marker, separated by a run of closing tags and
# newlines whose shape differs between a revised paper and a single-version one.
ARXIV_DATE_RE = re.compile(
    r'\[v1\](?:\s|<[^>]*>)*[A-Z][a-z]{2},\s*(\d{1,2}\s+\w+\s+\d{4})')


def arxiv_date(arxiv_id):
    """Submission date of an arXiv preprint, as '12 October 2026'.

    DBLP carries only the year, but a preprint with no published version is
    identified by when it went up, so the homepage shows the full date. Returns
    '' on any failure; the caller falls back to the year alone.
    """
    try:
        url = 'https://arxiv.org/abs/%s' % arxiv_id
        req = urllib.request.Request(url, headers={'User-Agent': 'homepage-build'})
        with urllib.request.urlopen(req, timeout=30) as resp:
            page = resp.read().decode('utf-8', 'replace')
    except Exception:
        return ''
    m = ARXIV_DATE_RE.search(page)
    if not m:
        return ''
    day, month, year = m.group(1).split()
    full = {'Jan': 'January', 'Feb': 'February', 'Mar': 'March', 'Apr': 'April',
            'May': 'May', 'Jun': 'June', 'Jul': 'July', 'Aug': 'August',
            'Sep': 'September', 'Oct': 'October', 'Nov': 'November',
            'Dec': 'December'}
    return '%s %s %s' % (int(day), full.get(month[:3], month), year)


def venue_of(pub):
    if pub.tag == 'article':
        return pub.findtext('journal', '')
    return pub.findtext('booktitle', '')


def clean_name(raw):
    # DBLP appends a disambiguation number ("Christian Konrad 0001") when
    # the name is shared with someone else in their database
    return html.escape(re.sub(r'\s+\d{4}$', '', raw or ''))


def authors_of(pub, my_pid):
    out = []
    for a in pub.findall('author'):
        mine = a.get('pid') == my_pid
        name = clean_name(a.text)
        out.append('<strong>%s</strong>' % name if mine else name)
    if len(out) > 1:
        return ', '.join(out[:-1]) + ' and ' + out[-1]
    return out[0] if out else ''


def authors_excl_self_of(pub, my_pid):
    """Co-author list for the homepage's 'with ...' line — self omitted, since
    the page is already about him."""
    out = [clean_name(a.text) for a in pub.findall('author') if a.get('pid') != my_pid]
    if len(out) > 1:
        return ', '.join(out[:-1]) + ' and ' + out[-1]
    return out[0] if out else ''


def fetch(pid):
    url = DBLP_XML % pid
    with urllib.request.urlopen(url, timeout=30) as resp:
        return resp.read()


def selected_papers_block(entries):
    this_year = datetime.date.today().year
    cutoff = this_year - SELECTED_WINDOW_YEARS
    eligible = [e for e in entries if e['year'] >= cutoff]

    def rank(e):
        try:
            return VENUE_PREFERENCE.index(e['venue'])
        except ValueError:
            return len(VENUE_PREFERENCE)

    eligible.sort(key=lambda e: (-e['year'], rank(e), e['title']))
    eligible = eligible[:SELECTED_MAX]

    rows = ['<ul>']
    for e in eligible:
        title = html.escape(e['title'])
        head = '<a href="%s">%s</a>' % (html.escape(e['url']), title) if e['url'] else title
        # A preprint with no published version is dated to the day: the posting
        # date is what identifies it. Published papers keep venue + year.
        stamp = ''
        if e['arxiv'] and e['venue'] == 'CoRR':
            stamp = arxiv_date(e['arxiv'])
        if stamp:
            label = 'arXiv&nbsp;%s' % stamp.replace(' ', '&nbsp;')
        else:
            label = '%s&nbsp;%s' % (html.escape(e['venue']), e['year'])
        line = '  <li>%s<span class="venue">%s</span>' % (head, label)
        if e['arxiv'] and stamp:
            e = dict(e, arxiv='')  # the title already links to arXiv
        if e['arxiv']:
            line += ' <a class="arxiv" href="https://arxiv.org/abs/%s">arXiv</a>' % e['arxiv']
        if e['authors_excl_self']:
            line += '<br>\n      <span class="meta">with %s</span>' % e['authors_excl_self']
        rows.append(line + '</li>')
    rows.append('</ul>')
    return '\n'.join(rows), len(eligible)


def update_index(entries, index_path):
    block, n = selected_papers_block(entries)
    text = Path(index_path).read_text(encoding='utf-8')
    pattern = re.compile(re.escape(INDEX_START) + r'.*?' + re.escape(INDEX_END), re.S)
    if not pattern.search(text):
        sys.exit('%s: markers %s / %s not found' % (index_path, INDEX_START, INDEX_END))
    replacement = '%s\n<!-- generated by scripts/dblp2html.py — do not hand-edit between these markers -->\n%s\n%s' % (
        INDEX_START, block, INDEX_END)
    text = pattern.sub(lambda _: replacement, text)
    Path(index_path).write_text(text, encoding='utf-8')
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--pid', default='h/MMHalldorsson', help='DBLP person id')
    ap.add_argument('-o', '--out', default='publications.html')
    ap.add_argument('--index', default='index.html',
                    help='homepage whose selected-papers block gets rewritten '
                         '(pass empty string to skip)')
    args = ap.parse_args()

    try:
        xml_bytes = fetch(args.pid)
    except OSError as err:
        sys.exit('Could not reach DBLP: %s' % err)

    root = ET.fromstring(xml_bytes)
    records = [list(r)[0] for r in root.findall('r')]

    published, preprints = [], []
    for pub in records:
        if pub.tag == 'article' and pub.get('publtype') == 'informal':
            preprints.append(pub)
        elif pub.tag in PUB_TYPES:
            published.append(pub)

    arxiv_by_title = {}
    for pub in preprints:
        key = norm_title(pub.findtext('title', ''))
        if key:
            arxiv_by_title.setdefault(key, pub)

    entries = []
    for pub in published:
        key = norm_title(pub.findtext('title', ''))
        arxiv_pub = arxiv_by_title.pop(key, None)
        entries.append({
            'title': (pub.findtext('title', 'Untitled')).rstrip('.'),
            'year': int(pub.findtext('year', '0') or 0),
            'venue': venue_of(pub),
            'url': doi_url_of(pub),
            'authors': authors_of(pub, args.pid),
            'authors_excl_self': authors_excl_self_of(pub, args.pid),
            'arxiv': arxiv_id_of(arxiv_pub) if arxiv_pub is not None else None,
        })

    # leftover preprints: no published version yet, listed as arXiv entries themselves
    for pub in arxiv_by_title.values():
        aid = arxiv_id_of(pub)
        entries.append({
            'title': (pub.findtext('title', 'Untitled')).rstrip('.'),
            'year': int(pub.findtext('year', '0') or 0),
            'venue': 'arXiv',
            'url': 'https://arxiv.org/abs/%s' % aid if aid else '',
            'authors': authors_of(pub, args.pid),
            'authors_excl_self': authors_excl_self_of(pub, args.pid),
            'arxiv': None,
        })

    entries.sort(key=lambda e: (-e['year'], e['title']))

    rows, current = [], None
    for e in entries:
        y = e['year'] or 'Undated'
        if y != current:
            if current is not None:
                rows.append('  </ul>')
            current = y
            rows.append('  <h2>%s</h2>\n  <ul>' % y)
        title = html.escape(e['title'])
        head = '<a href="%s">%s</a>' % (html.escape(e['url']), title) if e['url'] else title
        line = '    <li>%s' % head
        if e['venue']:
            line += '<span class="venue">%s</span>' % html.escape(e['venue'])
        if e['arxiv']:
            line += ' <a class="arxiv" href="https://arxiv.org/abs/%s">arXiv</a>' % e['arxiv']
        if e['authors']:
            line += '<br><span class="meta">%s</span>' % e['authors']
        rows.append(line + '</li>')
    rows.append('  </ul>')

    page = PAGE % {'count': len(entries), 'body': '\n'.join(rows)}
    with open(args.out, 'w', encoding='utf-8') as f:
        f.write(page)
    print('Wrote %s — %d publications from DBLP (%s).' % (args.out, len(entries), args.pid))

    if args.index:
        n = update_index(entries, args.index)
        print('Updated %s — %d selected papers (last ~24mo, recency then %s preferred).' %
              (args.index, n, ', '.join(VENUE_PREFERENCE)))


PAGE = '''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Publications — Magnús M. Halldórsson</title>
<style>
  :root{--bg:#fbfaf7;--fg:#1c1e1d;--soft:#5b625f;--faint:#8d9591;
        --rule:#dcdcd6;--link:#1a5f52;--mark:#f0ede4;
        --serif:"Iowan Old Style","Palatino Linotype",Palatino,Georgia,serif;
        --sans:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
  @media (prefers-color-scheme:dark){:root{--bg:#14171a;--fg:#e6e9e7;--soft:#a3adaa;
        --faint:#77817e;--rule:#2b3134;--link:#63c3ae;--mark:#1e2427}}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--fg);font-family:var(--serif);
       font-size:17px;line-height:1.55;padding:clamp(1.5rem,5vw,4rem) 1.25rem 6rem}
  .wrap{max-width:44rem;margin:0 auto}
  a{color:var(--link);text-decoration:none;border-bottom:1px solid rgba(128,128,128,.35)}
  a:hover{border-bottom-color:currentColor}
  h1{font-size:1.9rem;margin:0 0 .2rem;letter-spacing:-.02em}
  .back{font-family:var(--sans);font-size:.85rem}
  h2{font-family:var(--sans);font-size:.72rem;text-transform:uppercase;letter-spacing:.15em;
     color:var(--faint);font-weight:700;margin:2.2rem 0 .6rem;
     border-bottom:1px solid var(--rule);padding-bottom:.3rem}
  ul{margin:0;padding-left:1.15rem}
  li{margin-bottom:.7rem}
  .venue{font-family:var(--sans);font-size:.76rem;color:var(--faint);background:var(--mark);
         padding:.1rem .4rem;border-radius:3px;margin-left:.35rem}
  .arxiv{font-family:var(--sans);font-size:.76rem;margin-left:.35rem;white-space:nowrap}
  .meta{font-family:var(--sans);font-size:.8rem;color:var(--soft)}
  .note{font-family:var(--sans);font-size:.8rem;color:var(--faint);margin:.4rem 0 2rem}
</style>
</head>
<body>
<div class="wrap">
  <h1>Publications</h1>
  <p class="back"><a href="index.html">&larr; Magnús M. Halldórsson</a></p>
  <p class="note">%(count)d entries, generated from <a href="https://dblp.org/pid/h/MMHalldorsson.html">DBLP</a>. Not hand-maintained.
  Citation counts on <a href="https://scholar.google.com/citations?user=olerUhcAAAAJ">Google Scholar</a>.</p>
%(body)s
</div>
</body>
</html>
'''

if __name__ == '__main__':
    main()
