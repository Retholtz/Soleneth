import json
import os
import subprocess
import unittest
from html.parser import HTMLParser


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX_HTML_PATH = os.path.join(REPO_ROOT, "ui", "static", "index.html")
SETTINGS_JS_PATH = os.path.join(REPO_ROOT, "ui", "static", "settings.js")


class _Node:
    def __init__(self, tag, attrs, parent=None):
        self.tag = tag
        self.attrs = dict(attrs)
        self.parent = parent
        self.children = []

    @property
    def classes(self):
        return set((self.attrs.get("class") or "").split())

    def find_all(self, predicate):
        results = []
        for child in self.children:
            if predicate(child):
                results.append(child)
            results.extend(child.find_all(predicate))
        return results

    def find_first(self, predicate):
        matches = self.find_all(predicate)
        return matches[0] if matches else None

    def direct_children(self, predicate):
        return [c for c in self.children if predicate(c)]


class _MiniDOMParser(HTMLParser):
    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img",
        "input", "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self):
        super().__init__()
        self.root = _Node("document", [])
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag.lower(), attrs, parent=self.stack[-1])
        self.stack[-1].children.append(node)
        if tag.lower() not in self.VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = _Node(tag.lower(), attrs, parent=self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        tag = tag.lower()
        for idx in range(len(self.stack) - 1, 0, -1):
            if self.stack[idx].tag == tag:
                self.stack = self.stack[:idx]
                break


def _parse_index_html():
    with open(INDEX_HTML_PATH, "r", encoding="utf-8") as fh:
        parser = _MiniDOMParser()
        parser.feed(fh.read())
    return parser.root


class TestCollapsibleTabsMarkup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = _parse_index_html()

    def _get_tab(self, tab_id):
        tab = self.root.find_first(lambda n: n.attrs.get("id") == tab_id)
        self.assertIsNotNone(tab, f"Missing tab element #{tab_id}")
        return tab

    def test_all_three_tabs_have_toolbar_buttons(self):
        expected = [
            ("tab-settings", "btnSettingsExpandAll", "btnSettingsCollapseAll"),
            ("tab-preferences", "btnPreferencesExpandAll", "btnPreferencesCollapseAll"),
            ("tab-accounts", "btnAccountsExpandAll", "btnAccountsCollapseAll"),
        ]
        for tab_id, expand_id, collapse_id in expected:
            tab = self._get_tab(tab_id)
            toolbar = tab.find_first(lambda n: "settings-toolbar" in n.classes)
            self.assertIsNotNone(toolbar, f"#{tab_id} missing .settings-toolbar")
            expand_btn = toolbar.find_first(lambda n: n.attrs.get("id") == expand_id)
            collapse_btn = toolbar.find_first(lambda n: n.attrs.get("id") == collapse_id)
            self.assertIsNotNone(expand_btn, f"#{tab_id} missing #{expand_id}")
            self.assertIsNotNone(collapse_btn, f"#{tab_id} missing #{collapse_id}")

    def test_preferences_and_accounts_accordion_structure(self):
        expected_sections = {
            "tab-preferences": [
                ("pref_identity", True),
                ("pref_briefings", False),
                ("pref_facts", False),
                ("pref_dictionary", False),
            ],
            "tab-accounts": [
                ("acct_email", True),
                ("acct_gaming", False),
                ("acct_discord", False),
                ("acct_streaming", False),
                ("acct_replay", False),
                ("acct_companion", False),
                ("acct_media", False),
            ],
        }
        seen_keys = set()
        for tab_id, specs in expected_sections.items():
            tab = self._get_tab(tab_id)
            accordions = tab.find_all(lambda n: "settings-accordion" in n.classes)
            actual_keys = [a.attrs.get("data-settings-section") for a in accordions]
            self.assertEqual(actual_keys, [s[0] for s in specs], f"Unexpected sections in #{tab_id}")

            for acc, (key, default_open) in zip(accordions, specs):
                self.assertNotIn(key, seen_keys, f"Duplicate data-settings-section: {key}")
                seen_keys.add(key)

                self.assertEqual("collapsed" not in acc.classes, default_open, f"Default state mismatch for {key}")
                self.assertNotIn("margin-top: 16px", acc.attrs.get("style", ""), f"Redundant margin-top on {key}")

                headers = acc.direct_children(lambda n: "card-header" in n.classes)
                self.assertEqual(len(headers), 1, f"Expected 1 direct .card-header in {key}")
                header = headers[0]
                self.assertEqual(header.attrs.get("role"), "button", f"{key} header role must be button")
                self.assertEqual(header.attrs.get("tabindex"), "0", f"{key} header tabindex must be 0")
                self.assertEqual(
                    header.attrs.get("aria-expanded"),
                    "true" if default_open else "false",
                    f"{key} aria-expanded mismatch",
                )
                chevron = header.find_first(lambda n: "settings-accordion-chevron" in n.classes)
                self.assertIsNotNone(chevron, f"{key} missing .settings-accordion-chevron")

                bodies = acc.direct_children(lambda n: "card-body" in n.classes)
                self.assertEqual(len(bodies), 1, f"Expected 1 direct .card-body in {key}")

    def test_existing_key_ids_preserved(self):
        for elem_id in (
            "connectedAccountsCard",
            "connectedGamingCard",
            "connectedDiscordCard",
            "connectedStreamingCard",
            "replayCaptureCard",
            "companionDeckCard",
            "streamingAccountsCard",
            "factsCountBadge",
            "dictCountBadge",
            "btn-open-companion-setup",
        ):
            self.assertIsNotNone(
                self.root.find_first(lambda n, eid=elem_id: n.attrs.get("id") == eid),
                f"Expected element #{elem_id} to remain present",
            )


class TestWireSettingsAccordionsBehavior(unittest.TestCase):
    def test_wire_accordions_node_fixture(self):
        js_harness = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('const SETTINGS_ACCORDION_STORAGE_KEY');
const end = src.indexOf('// Inline Explanatory Image Cards');
assert(start > 0 && end > start, 'Could not slice accordion code from settings.js');
const snippet = src.slice(start, end);

function makeClassList(initial = []) {
  const s = new Set(initial);
  return {
    add: (c) => s.add(c),
    remove: (c) => s.delete(c),
    contains: (c) => s.has(c),
    toggle: (c, force) => {
      if (force === undefined) {
        if (s.has(c)) { s.delete(c); return false; }
        s.add(c); return true;
      }
      if (force) s.add(c); else s.delete(c);
      return Boolean(force);
    },
  };
}

function makeEl({ id = '', classes = [], dataset = {}, attrs = {} } = {}) {
  const listeners = {};
  const el = {
    id,
    classList: makeClassList(classes),
    dataset: { ...dataset },
    attrs: { ...attrs },
    children: [],
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k]; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    dispatch(type, evt = {}) {
      const e = { target: this, prevented: false, preventDefault() { this.prevented = true; }, ...evt };
      (listeners[type] || []).forEach((fn) => fn(e));
      return e;
    },
    closest() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  return el;
}

function makeSection(key, { nested = false, id = '', initiallyCollapsed = true, withInteractiveBtn = false } = {}) {
  const sec = makeEl({
    id,
    classes: [nested ? 'settings-nested-accordion' : 'settings-accordion', ...(initiallyCollapsed ? ['collapsed'] : [])],
    dataset: { settingsSection: key },
  });
  const headerClass = nested ? 'settings-nested-header' : 'card-header';
  const header = makeEl({ classes: [headerClass] });
  sec.header = header;
  if (withInteractiveBtn) {
    const btn = makeEl({ id: 'btn-open-companion-setup' });
    btn.closest = (sel) => (sel.includes('button') ? btn : null);
    sec.interactiveBtn = btn;
  }
  sec.querySelector = (sel) => (sel === `:scope > .${headerClass}` ? header : null);
  return sec;
}

const byId = {};
const tabs = {
  'tab-settings': [
    makeSection('identity', { initiallyCollapsed: false }),
    makeSection('models'),
    makeSection('hud_vr', { nested: true, id: 'settings-vr-accordion' }),
  ],
  'tab-preferences': [
    makeSection('pref_identity', { initiallyCollapsed: false }),
    makeSection('pref_briefings'),
    makeSection('pref_facts'),
    makeSection('pref_dictionary'),
  ],
  'tab-accounts': [
    makeSection('acct_email', { initiallyCollapsed: false }),
    makeSection('acct_gaming'),
    makeSection('acct_companion', { withInteractiveBtn: true }),
    makeSection('acct_media'),
  ],
};

Object.entries(tabs).forEach(([tabId, secs]) => {
  const tab = makeEl({ id: tabId });
  tab.querySelectorAll = (sel) => {
    const wantNested = sel.includes('.settings-nested-accordion');
    return secs.filter((s) => wantNested || !s.classList.contains('settings-nested-accordion'));
  };
  byId[tabId] = tab;
});

[
  'btnSettingsExpandAll', 'btnSettingsCollapseAll',
  'btnPreferencesExpandAll', 'btnPreferencesCollapseAll',
  'btnAccountsExpandAll', 'btnAccountsCollapseAll',
].forEach((id) => { byId[id] = makeEl({ id }); });
byId['settings-vr-accordion'] = tabs['tab-settings'][2];

const allSections = Object.values(tabs).flat();
const storage = {};
const context = {
  document: {
    getElementById: (id) => byId[id] || null,
    querySelectorAll: () => allSections,
  },
  window: {
    localStorage: {
      getItem: (k) => (Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null),
      setItem: (k, v) => { storage[k] = String(v); },
    },
  },
  Set, Object, JSON, Boolean, Array,
};

vm.runInNewContext(snippet + '\nwireSettingsAccordions();', context);

// 1. Default open/collapsed states
assert.strictEqual(tabs['tab-settings'][0].classList.contains('collapsed'), false);
assert.strictEqual(tabs['tab-settings'][1].classList.contains('collapsed'), true);
assert.strictEqual(tabs['tab-preferences'][0].classList.contains('collapsed'), false);
assert.strictEqual(tabs['tab-preferences'][1].classList.contains('collapsed'), true);
assert.strictEqual(tabs['tab-accounts'][0].classList.contains('collapsed'), false);
assert.strictEqual(tabs['tab-accounts'][1].classList.contains('collapsed'), true);

// 2. Header click toggles and persists to localStorage
tabs['tab-preferences'][1].header.dispatch('click');
assert.strictEqual(tabs['tab-preferences'][1].classList.contains('collapsed'), false);
assert.strictEqual(tabs['tab-preferences'][1].header.getAttribute('aria-expanded'), 'true');
let saved = JSON.parse(storage['soleneth_settings_accordions_v1']);
assert.strictEqual(saved.pref_briefings, true);

// 3. Keyboard Enter and Space toggle and call preventDefault
const enterEvt = tabs['tab-accounts'][1].header.dispatch('keydown', { key: 'Enter' });
assert.strictEqual(enterEvt.prevented, true);
assert.strictEqual(tabs['tab-accounts'][1].classList.contains('collapsed'), false);
const spaceEvt = tabs['tab-accounts'][1].header.dispatch('keydown', { key: ' ' });
assert.strictEqual(spaceEvt.prevented, true);
assert.strictEqual(tabs['tab-accounts'][1].classList.contains('collapsed'), true);

// 4. Interactive button click inside header does NOT toggle
const companionSec = tabs['tab-accounts'][2];
companionSec.header.dispatch('click', { target: companionSec.interactiveBtn });
assert.strictEqual(companionSec.classList.contains('collapsed'), true);

// 5. Interactive button keydown inside header does NOT toggle
const btnKeyEvt = companionSec.header.dispatch('keydown', { target: companionSec.interactiveBtn, key: 'Enter' });
assert.strictEqual(btnKeyEvt.prevented, false);
assert.strictEqual(companionSec.classList.contains('collapsed'), true);

// 6. Per-tab scoping for Expand All / Collapse All
byId['btnPreferencesExpandAll'].dispatch('click');
assert(tabs['tab-preferences'].every((s) => !s.classList.contains('collapsed')));
assert.strictEqual(tabs['tab-accounts'][2].classList.contains('collapsed'), true);
assert.strictEqual(tabs['tab-settings'][1].classList.contains('collapsed'), true);

byId['btnPreferencesCollapseAll'].dispatch('click');
assert(tabs['tab-preferences'].every((s) => s.classList.contains('collapsed')));
assert.strictEqual(tabs['tab-accounts'][0].classList.contains('collapsed'), false);
assert.strictEqual(tabs['tab-settings'][0].classList.contains('collapsed'), false);

// 7. Settings Expand All preserves collapsed nested #settings-vr-accordion
byId['btnSettingsExpandAll'].dispatch('click');
assert.strictEqual(tabs['tab-settings'][0].classList.contains('collapsed'), false);
assert.strictEqual(tabs['tab-settings'][1].classList.contains('collapsed'), false);
assert.strictEqual(tabs['tab-settings'][2].classList.contains('collapsed'), true);
saved = JSON.parse(storage['soleneth_settings_accordions_v1']);
assert.strictEqual(saved.hud_vr, false);

// 8. Accounts Expand All / Collapse All scoped strictly to tab-accounts
byId['btnAccountsExpandAll'].dispatch('click');
assert(tabs['tab-accounts'].every((s) => !s.classList.contains('collapsed')));
assert(tabs['tab-preferences'].every((s) => s.classList.contains('collapsed')));

byId['btnAccountsCollapseAll'].dispatch('click');
assert(tabs['tab-accounts'].every((s) => s.classList.contains('collapsed')));
assert.strictEqual(tabs['tab-settings'][0].classList.contains('collapsed'), false);

console.log(JSON.stringify({ ok: true }));
"""
        proc = subprocess.run(
            ["node", "-e", js_harness, SETTINGS_JS_PATH],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node harness failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertTrue(json.loads(proc.stdout.strip()).get("ok"))


if __name__ == "__main__":
    unittest.main()
