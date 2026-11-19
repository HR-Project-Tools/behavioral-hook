"""The developer's own copy of the result, as a self-contained HTML page.

No scripts, no network references, no fonts fetched from anywhere. The page
carries a Content-Security-Policy that forbids all of it, so the file is safe
to open from an email attachment and renders identically offline.
"""

import html
import time

from . import config

INK, MUTE, RULE = "#151C24", "#5E6874", "#C9CFD6"
SLATE, GRAPH, BRICK, OLIVE = "#3E5C76", "#414852", "#8C4A32", "#5A6B38"

UNIT_LABELS = {"seconds": "s", "minutes": "min"}

_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,
     'Helvetica Neue',Arial,sans-serif;
     color:%(ink)s;background:#fff;line-height:1.65;font-size:14px;
     max-width:62rem;margin:0 auto;padding:2rem 1rem}
header{border-bottom:2.5px solid %(graph)s;padding-bottom:.6rem;margin-bottom:1rem}
h1{font-size:1.5rem;color:%(slate)s}
.sub{color:%(mute)s;font-size:.85rem;margin-top:.2rem}
h2{font-size:1.1rem;color:%(slate)s;margin:1.6rem 0 .3rem;
   border-bottom:1px solid %(rule)s;padding-bottom:.3rem}
.purpose{color:%(mute)s;font-size:.85rem;margin-bottom:.6rem}
table{width:100%%;border-collapse:collapse;font-size:.88rem}
th{background:%(graph)s;color:#fff;text-align:left;padding:.4rem .6rem}
td{border-bottom:1px solid #E6E9ED;padding:.4rem .6rem;vertical-align:top}
tr:nth-child(even) td{background:#FAFBFC}
.num{font-weight:700;color:%(slate)s;white-space:nowrap}
.q{color:%(mute)s;font-size:.82rem}
.thin{color:%(brick)s;font-size:.78rem}
.na{color:%(mute)s}
.note{background:#F6F8FA;border-left:4px solid %(slate)s;padding:.6rem .9rem;
      margin:.8rem 0;font-size:.85rem}
.warn{background:#FDF6F2;border-left:4px solid %(brick)s;padding:.6rem .9rem;
      margin:.8rem 0;font-size:.85rem}
.bars{font-size:.8rem}
.bar{display:inline-block;height:.55rem;background:%(olive)s;vertical-align:middle;
     border-radius:2px;margin-right:.5rem}
footer{margin-top:2rem;border-top:1px solid %(rule)s;padding-top:.6rem;
       color:%(mute)s;font-size:.78rem}
""" % {"ink": INK, "mute": MUTE, "rule": RULE, "slate": SLATE,
       "graph": GRAPH, "brick": BRICK, "olive": OLIVE}


def esc(value):
    return html.escape(str(value), quote=True)


def _num(value):
    """Render a number with thousands separators, integers without a point."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return "{:,}".format(value) if isinstance(value, int) else str(value)


def _duration(value, unit):
    """A duration in the largest unit that keeps it readable."""
    seconds = value * 60 if unit == "minutes" else value
    if seconds < 60:
        return "%s s" % _num(round(seconds, 1))
    if seconds < 3600:
        return "%s min" % _num(round(seconds / 60, 1))
    return "%s h" % _num(round(seconds / 3600, 1))


def _format(item):
    """Render one metric's value for a human, or say plainly that it is absent."""
    value, unit = item["value"], item["unit"]
    if value is None or value == {} or unit == "unavailable":
        return '<span class="na">not available</span>'

    if unit == "share":
        return '<span class="num">%s%%</span>' % _num(round(value * 100))
    if unit in ("seconds", "minutes"):
        text = '<span class="num">%s</span>' % _duration(value, unit)
        if item.get("p90") is not None:
            text += ('<div class="q">median &middot; 9 in 10 under %s</div>'
                     % _duration(item["p90"], unit))
        return text
    if unit == "ratio":
        return '<span class="num">%s</span>' % _num(round(value, 2))
    if unit == "count":
        return '<span class="num">%s</span>' % _num(value)
    if unit == "flag":
        return '<span class="num">%s</span>' % ("yes" if value else "no")
    if unit == "pair":
        return '<span class="num">+%s / −%s</span>' % (
            _num(value.get("added", 0)), _num(value.get("removed", 0)))
    if unit in ("tally", "histogram"):
        if not isinstance(value, dict) or not value:
            return '<span class="na">not available</span>'
        top = max(value.values()) or 1
        rows = []
        for name, count in list(value.items())[:8]:
            width = max(2, round(60 * count / top))
            label = name
            rows.append(
                '<div><span class="bar" style="width:%dpx"></span>'
                '%s <span class="num">%s</span></div>'
                % (width, esc(label), _num(count)))
        return '<div class="bars">%s</div>' % "".join(rows)
    return esc(value)


def render(result, name):
    """Build the full page for one participant."""
    span = result["span"]
    source = result["source"]
    blocks = []

    for category in result["categories"]:
        rows = []
        for item in category["items"]:
            support = ""
            if item["thin"] and item["n"]:
                support = ('<div class="thin">too few observations '
                           '(%s)</div>' % _num(item["n"]))
            elif item["n"]:
                support = ('<div class="q">%s observations</div>'
                           % _num(item["n"]))
            note = ('<div class="q">%s</div>' % esc(item["note"])
                    if item["note"] else "")
            rows.append(
                "<tr><td><b>%s</b><div class='q'>%s</div></td>"
                "<td style='width:32%%'>%s%s%s</td></tr>"
                % (esc(item["title"]), esc(item["question"]),
                   _format(item), support, note))
        blocks.append(
            "<h2>%s</h2><div class='purpose'>%s</div>"
            "<table><tr><th>Metric</th><th>Value</th></tr>%s</table>"
            % (esc(category["title"]), esc(category["purpose"]), "".join(rows)))

    damaged = ""
    if source["damaged_lines"] or source["truncated"]:
        damaged = (
            '<div class="warn"><b>Data-quality note.</b> %s unreadable line(s) '
            'were skipped%s. This usually means recording was interrupted '
            'mid-write, and it does not affect the accuracy of the rest.</div>'
            % (_num(source["damaged_lines"]),
               ", and reading reached its configured ceiling"
               if source["truncated"] else ""))

    body = """
<header>
  <h1>Hook report &mdash; %(name)s</h1>
  <div class="sub">How this developer worked with AI coding tools &middot;
      generated %(when)s</div>
</header>
<div class="note">
This report was produced entirely on this machine. It contains no text from any
conversation, no file contents, and no file or project names. Before sending
it, <code>./wbt review</code> shows you exactly this content.
</div>
<table>
<tr><th>Scope</th><th>Value</th></tr>
<tr><td>Days covered</td><td class="num">%(days)s</td></tr>
<tr><td>Sessions analysed</td><td class="num">%(sessions)s</td></tr>
<tr><td>Events read</td><td class="num">%(events)s</td></tr>
</table>
%(damaged)s
%(blocks)s
<footer>Behavioural telemetry hook &middot; Deterministic: the same input
always produces these same numbers.</footer>
""" % {
        "name": esc(name), "when": time.strftime("%Y-%m-%d"),
        "days": _num(span["days"]), "sessions": _num(span["sessions"]),
        "events": _num(source["events_read"]),
        "damaged": damaged, "blocks": "".join(blocks),
    }

    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:\">"
        "<title>Hook report - %s</title><style>%s</style></head><body>%s</body></html>"
        % (esc(name), _CSS, body))
