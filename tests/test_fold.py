#!/usr/bin/env python3
"""Browser-free checks for the fold's state rules (dashboard/static/js/fold.js).

Panes re-render on every websocket update, so a fold's open state has to come
from what the operator last chose rather than from the markup's default.
"""

import json
import os
import subprocess
import unittest

REPO = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
FOLD = os.path.join(REPO, "dashboard", "static", "js", "fold.js")


def run_node(body):
    script = """
const values=new Map();
globalThis.localStorage={getItem:key=>values.has(key)?values.get(key):null,
 setItem:(key,value)=>values.set(key,String(value))};
const Fold=require(process.argv[1]);
const out=value=>process.stdout.write(JSON.stringify(value));
""" + body
    result = subprocess.run(["node", "-e", script, FOLD], check=True,
                            capture_output=True, text=True)
    return json.loads(result.stdout)


class FoldStateTests(unittest.TestCase):
    def test_default_applies_until_the_operator_chooses(self):
        result = run_node("""
out([Fold.isOpen('a',{open:true}), Fold.isOpen('a',{open:false}), Fold.isOpen('a')]);
""")
        self.assertEqual(result, [True, False, False])

    def test_stored_choice_beats_the_default_under_one_key_per_fold(self):
        result = run_node("""
localStorage.setItem(Fold.PREFIX+'a','0'); localStorage.setItem(Fold.PREFIX+'b','1');
out({a:Fold.isOpen('a',{open:true}), b:Fold.isOpen('b',{open:false}),
     c:Fold.isOpen('c',{open:true}), keys:[...values.keys()].sort()});
""")
        self.assertEqual(result, {"a": False, "b": True, "c": True,
                                  "keys": ["bopos-fold:a", "bopos-fold:b"]})

    def test_problem_opens_a_fold_the_operator_closed(self):
        result = run_node("""
localStorage.setItem(Fold.PREFIX+'a','0');
out([Fold.isOpen('a',{problem:true}), Fold.isOpen('a',{problem:false})]);
""")
        self.assertEqual(result, [True, False])

    def test_html_renders_state_marks_and_escapes_text(self):
        result = run_node("""
localStorage.setItem(Fold.PREFIX+'x','1');
out({open:Fold.html({id:'x',title:'A <b>',summary:'3 & 4',body:'<p>ok</p>'}),
     shut:Fold.html({id:'y',title:'T'}),
     bad:Fold.html({id:'y',title:'T',problem:true,card:true})});
""")
        self.assertIn('data-fold="x" open>', result["open"])
        self.assertIn('<span class="fold-title">A &lt;b&gt;</span>', result["open"])
        self.assertIn('<span class="fold-summary">3 &amp; 4</span>', result["open"])
        self.assertIn('<div class="fold-body"><p>ok</p></div>', result["open"])
        self.assertNotIn(" open", result["shut"])
        self.assertIn('aria-label="warning" hidden>', result["shut"])
        self.assertIn('class="fold fold-card"', result["bad"])
        self.assertIn("data-fold-problem open>", result["bad"])
        self.assertNotIn('aria-label="warning" hidden', result["bad"])

    def test_optional_fault_keeps_normal_fact_separate_and_escapes_both(self):
        result = run_node("""
out(Fold.html({id:'audio',title:'Audio',problem:true,
 fault:'Card <missing>',summary:'44100 & 512'}));
""")
        self.assertIn('data-fold-fault', result)
        self.assertIn('<span class="fold-fault">Card &lt;missing&gt;</span>', result)
        self.assertIn('<span class="fold-fact">44100 &amp; 512</span>', result)

    def test_unreadable_storage_falls_back_to_the_default(self):
        result = run_node("""
globalThis.localStorage={getItem(){throw new Error('denied')},setItem(){throw new Error('denied')}};
out(Fold.isOpen('a',{open:true}));
""")
        self.assertTrue(result)


if __name__ == "__main__":
    unittest.main()
