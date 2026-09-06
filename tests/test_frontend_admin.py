"""
Frontend tests for the admin panel (src/frontend/admin_interface.html).

The panel is a single self-contained HTML file with inline JS and no build
step, so there is nothing to import. These tests instead:

  1. Structure  - every element the JS reaches for exists in the markup, every
                  tab has a matching section, every <label for> resolves.
  2. Wiring     - every API path the panel calls matches a route registered on
                  the FastAPI app.
  3. Regression - the sections that used to display fabricated data are still
                  driven by real endpoints.
  4. Logic      - the pure JS helpers and renderers are executed in Node with a
                  minimal fake `document`. Skipped (not failed) if node is
                  absent; GitHub's ubuntu-latest runners ship it.

Run: python tests/test_frontend_admin.py
"""

import sys
import re
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

# Run against a throwaway database, never the development one.
from test_support import use_temp_database

use_temp_database()

PANEL = Path(__file__).parent.parent / "src" / "frontend" / "admin_interface.html"

passed = 0
failed = 0
skipped = 0


def check(label, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS - {label}")
    else:
        failed += 1
        print(f"FAIL - {label}")


def skip(label, reason):
    global skipped
    skipped += 1
    print(f"SKIP - {label} ({reason})")


def script_of(html):
    """The panel's single inline <script> block."""
    blocks = re.findall(r"<script>(.*?)</script>", html, re.S)
    return "\n".join(blocks)


def extract_function(js, name):
    """Return the source of a top-level `function name(...)`, brace-matched.

    Used to lift the pure helpers out of a script that also touches the DOM at
    load time, so they can be run standalone under Node.
    """
    match = re.search(r"\bfunction\s+" + re.escape(name) + r"\s*\(", js)
    if not match:
        return None
    start = match.start()
    depth = 0
    for i in range(match.end() - 1, len(js)):
        if js[i] == "{":
            depth += 1
        elif js[i] == "}":
            depth -= 1
            if depth == 0:
                return js[start:i + 1]
    return None


# ===== 1. Structure =====

def test_structure(html, js):
    print("\n--- structure ---")

    ids_defined = set(re.findall(r'\sid="([\w-]+)"', html))
    ids_used = set(re.findall(r"getElementById\(['\"]([\w-]+)['\"]\)", js))
    missing = sorted(ids_used - ids_defined)
    check(f"every getElementById target exists in markup ({len(ids_used)} refs)", not missing)
    if missing:
        print(f"       missing: {missing}")

    tabs = set(re.findall(r'data-tab="([\w-]+)"', html))
    sections = set(re.findall(r'data-section="([\w-]+)"', html))
    check(f"every tab has a matching section ({len(tabs)} tabs)", tabs and tabs <= sections)
    if tabs - sections:
        print(f"       tabs with no section: {sorted(tabs - sections)}")

    # The two tabs ported off the retired Streamlit UI.
    check("security tab present", "security" in tabs)
    check("system tab present", "system" in tabs)

    labels = set(re.findall(r'<label for="([\w-]+)"', html))
    orphan_labels = sorted(labels - ids_defined)
    check("every <label for> resolves to an element", not orphan_labels)
    if orphan_labels:
        print(f"       orphan labels: {orphan_labels}")

    # Containers the renderers write into.
    for element_id in ["activity-feed", "security-alerts-body", "weak-topics-body",
                       "mastery-heatmap", "admin-students-body", "questions-body",
                       "report-subject", "report-student-list"]:
        check(f"container #{element_id} exists", element_id in ids_defined)


# ===== 2. Wiring =====

def test_wiring(html):
    print("\n--- backend wiring ---")
    try:
        import src.main as app_module
    except Exception as e:
        skip("panel API paths match registered routes", f"cannot import src.main: {e}")
        return

    defined = [r.path for r in app_module.app.routes if hasattr(r, "path")]

    called = set()
    for raw in re.findall(r"[`'\"](/(?:api|auth|admin|quiz)[^`'\"]*)", html):
        path = raw.split("?")[0]
        path = re.sub(r"\$\{[^}]+\}", "X", path)
        called.add(path)

    def resolves(path):
        for d in defined:
            if re.fullmatch(re.sub(r"\{[^}]+\}", r"[^/]+", d), path):
                return True
        return False

    unresolved = sorted(p for p in called if not resolves(p))
    check(f"every API path the panel calls exists ({len(called)} paths)", not unresolved)
    if unresolved:
        print(f"       unresolved: {unresolved}")

    # The endpoints the rebuilt sections depend on.
    for path in ["/admin/activity/recent", "/admin/reports/class-performance",
                 "/admin/reports/student-progress", "/admin/reports/weak-topics",
                 "/admin/security-alerts", "/admin/dashboard/usage"]:
        check(f"route {path} is registered", path in defined)


# ===== 3. Fabricated-data regressions =====

def test_no_fabricated_data(html):
    print("\n--- fabricated data regressions ---")

    # The activity feed used to be five hardcoded students.
    for name in ["Sarah Johnson", "Marcus Chen", "Emma Williams",
                 "David Kumar", "Lisa Thompson"]:
        check(f"hardcoded student {name!r} is gone", name not in html)

    check("activity feed is fetched, not inlined", "/admin/activity/recent" in html)

    # The Reports tab used to be a mockup with no handlers.
    check("reports buttons no longer claim to generate PDFs", "Generate PDF" not in html)
    for element_id in ["report-class-btn", "report-student-btn", "report-weak-btn"]:
        check(f"report button #{element_id} has a click handler",
              re.search(r"getElementById\(['\"]" + element_id + r"['\"]\)\s*\.addEventListener", html) is not None)

    # Subject list is derived from live data rather than hardcoded.
    check("subject picker is populated from data", "populateSubjectPicker" in html)


# ===== 4. JS logic under Node =====

JS_HARNESS = r"""
// Minimal fake DOM: the renderers only ever getElementById(...).innerHTML = ...
const __els = {};
global.document = {
  getElementById: (id) => (__els[id] = __els[id] || { innerHTML: '' }),
};

__FUNCTIONS__

const results = [];
const t = (label, actual, expected) =>
  results.push([label, JSON.stringify(actual) === JSON.stringify(expected), String(actual), String(expected)]);
const ok = (label, cond) => results.push([label, !!cond, String(cond), 'true']);

const iso = (msAgo) => new Date(Date.now() - msAgo).toISOString().replace('Z', '');

// --- parseStamp: the UTC-naive handling ---
t('parseStamp(null) is null', parseStamp(null), null);
t('parseStamp("") is null', parseStamp(''), null);
t('parseStamp("Never") is null', parseStamp('Never'), null);
t('parseStamp("garbage") is null', parseStamp('garbage'), null);
ok('parseStamp treats naive input as UTC',
   parseStamp('2026-01-15T12:00:00') === Date.UTC(2026, 0, 15, 12, 0, 0));
ok('parseStamp respects an explicit Z',
   parseStamp('2026-01-15T12:00:00Z') === Date.UTC(2026, 0, 15, 12, 0, 0));
ok('parseStamp respects an explicit offset',
   parseStamp('2026-01-15T12:00:00+00:00') === Date.UTC(2026, 0, 15, 12, 0, 0));

// --- relTime: regression for the "Invalid Date" bug ---
// GET /admin/user/{id} returns the literal string "Never" for a user who has
// never logged in; it must not reach the date formatter.
t('relTime("Never") renders Never', relTime('Never'), 'Never');
t('relTime(null) renders Never', relTime(null), 'Never');
t('relTime(undefined) renders Never', relTime(undefined), 'Never');
ok('relTime never renders "Invalid Date"',
   !['Never', null, undefined, '', 'garbage'].some(v => String(relTime(v)).includes('Invalid')));
t('relTime(now) is Today', relTime(iso(0)), 'Today');
t('relTime(1 day) is Yesterday', relTime(iso(86400000 + 60000)), 'Yesterday');
t('relTime(3 days)', relTime(iso(3 * 86400000 + 60000)), '3 days ago');

// --- relTimeFine: minute/hour granularity for the activity feed ---
t('relTimeFine("Never") is Unknown', relTimeFine('Never'), 'Unknown');
t('relTimeFine(null) is Unknown', relTimeFine(null), 'Unknown');
t('relTimeFine(now) is just now', relTimeFine(iso(0)), 'just now');
t('relTimeFine(10 min)', relTimeFine(iso(10 * 60000)), '10 min ago');
t('relTimeFine(1 hour) is singular', relTimeFine(iso(60 * 60000)), '1 hour ago');
t('relTimeFine(5 hours) is plural', relTimeFine(iso(5 * 60 * 60000)), '5 hours ago');
t('relTimeFine(2 days) delegates to relTime', relTimeFine(iso(2 * 86400000 + 60000)), '2 days ago');
ok('relTimeFine never reports a future time for a past stamp',
   !String(relTimeFine(iso(30 * 60000))).startsWith('-'));

// --- adminEsc ---
t('adminEsc escapes angle brackets', adminEsc('<b>'), '&lt;b&gt;');
t('adminEsc escapes ampersands', adminEsc('a & b'), 'a &amp; b');
t('adminEsc handles null', adminEsc(null), '');

// --- masteryClass thresholds ---
t('masteryClass(90) strong', masteryClass(90), 'heatmap-cell--strong');
t('masteryClass(80) strong at boundary', masteryClass(80), 'heatmap-cell--strong');
t('masteryClass(70) medium', masteryClass(70), 'heatmap-cell--medium');
t('masteryClass(65) medium at boundary', masteryClass(65), 'heatmap-cell--medium');
t('masteryClass(40) weak', masteryClass(40), 'heatmap-cell--weak');
t('masteryClass(0) none', masteryClass(0), 'heatmap-cell--none');

// --- renderActivity ---
renderActivity([]);
ok('renderActivity empty state', __els['activity-feed'].innerHTML.includes('No quiz activity yet'));

renderActivity([{ full_name: 'Ada Lovelace', username: 'ada', topic: 'Algebra',
                  score: 91.4, created_at: iso(10 * 60000) + 'Z' }]);
const feed = __els['activity-feed'].innerHTML;
ok('renderActivity shows the student name', feed.includes('Ada Lovelace'));
ok('renderActivity shows the topic', feed.includes('Completed Algebra quiz'));
ok('renderActivity rounds the score', feed.includes('91%'));
ok('renderActivity shows a relative time', feed.includes('10 min ago'));
ok('renderActivity keeps the activity-item markup contract',
   feed.includes('activity-item__info') && feed.includes('activity-item__score'));

renderActivity([{ username: 'x', topic: '<img src=x onerror=alert(1)>', score: 0,
                  created_at: iso(60000) + 'Z' }]);
ok('renderActivity escapes topic markup',
   !__els['activity-feed'].innerHTML.includes('<img src=x'));

renderActivity([{ username: 'noname', topic: 'T', score: 50, created_at: 'Never' }]);
ok('renderActivity survives an unparseable timestamp',
   !__els['activity-feed'].innerHTML.includes('Invalid'));
ok('renderActivity falls back to username when full_name is absent',
   __els['activity-feed'].innerHTML.includes('noname'));

// --- renderWeakTopics ---
renderWeakTopics([]);
ok('renderWeakTopics empty state', __els['weak-topics-body'].innerHTML.includes('No topics below 70%'));
renderWeakTopics([{ topic: 'Trig', subject: 'Maths', avg_score: 48.2, students: 1 }]);
ok('renderWeakTopics singular student', __els['weak-topics-body'].innerHTML.includes('1 student<'));
renderWeakTopics([{ topic: 'Trig', subject: 'Maths', avg_score: 48.2, students: 3 }]);
ok('renderWeakTopics plural students', __els['weak-topics-body'].innerHTML.includes('3 students'));

// --- renderHeatmap ---
renderHeatmap({});
ok('renderHeatmap empty state', __els['mastery-heatmap'].innerHTML.includes('No quiz data yet'));
renderHeatmap({ Maths: { by_difficulty: { easy: { avg: 90, count: 2 },
                                          medium: { avg: 0, count: 0 },
                                          hard: { avg: 55, count: 1 } } } });
const heat = __els['mastery-heatmap'].innerHTML;
ok('renderHeatmap renders a score', heat.includes('90%'));
ok('renderHeatmap dashes empty buckets', heat.includes('>—<'));
ok('renderHeatmap applies the strong class', heat.includes('heatmap-cell--strong'));

console.log(JSON.stringify(results));
"""

JS_FUNCTIONS = ["parseStamp", "relTime", "relTimeFine", "adminEsc",
                "masteryClass", "renderActivity", "renderWeakTopics", "renderHeatmap"]


def test_js_logic(js):
    print("\n--- javascript logic (node) ---")

    node = shutil.which("node")
    if not node:
        skip("javascript helper tests", "node not installed")
        return

    sources = []
    for name in JS_FUNCTIONS:
        src = extract_function(js, name)
        if src is None:
            check(f"function {name}() found in panel", False)
            return
        sources.append(src)

    harness = JS_HARNESS.replace("__FUNCTIONS__", "\n\n".join(sources))
    tmp = Path(tempfile.gettempdir()) / "admin_panel_js_tests.js"
    tmp.write_text(harness, encoding="utf-8")

    proc = subprocess.run([node, str(tmp)], capture_output=True, text=True)
    if proc.returncode != 0:
        check("node harness runs", False)
        print("       " + (proc.stderr or "").strip()[:600])
        return

    try:
        results = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check("node harness returns parseable results", False)
        print("       stdout: " + proc.stdout[:400])
        return

    for label, ok, actual, expected in results:
        check(label, ok)
        if not ok:
            print(f"       got {actual!r}, expected {expected!r}")


def main():
    print("=" * 60)
    print("FRONTEND TESTS - ADMIN PANEL")
    print("=" * 60)

    if not PANEL.exists():
        print(f"FAIL - admin_interface.html not found at {PANEL}")
        return 1

    html = PANEL.read_text(encoding="utf-8")
    js = script_of(html)

    check("panel has exactly one inline script block",
          len(re.findall(r"<script>(.*?)</script>", html, re.S)) == 1)

    test_structure(html, js)
    test_wiring(html)
    test_no_fabricated_data(html)
    test_js_logic(js)

    print("=" * 60)
    print(f"Result: {passed} passed, {failed} failed, {skipped} skipped")
    print("=" * 60)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
