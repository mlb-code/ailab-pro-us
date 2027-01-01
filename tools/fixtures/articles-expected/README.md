The approved text of every published article, as the page must show it (used by `tools/landing_test.py`).

One file per article, `<slug>.txt`: the title tag, the meta description, then the article from its heading to the end of
its Sources, one block per line, with no markup (no heading marks, list numbers, table bars or link addresses). The test
renders `site/_content/articles/<slug>.json` and fails when the words on the page differ from this file, so an edit to an
article cannot change approved wording without this file changing in the same commit. Change a file here only when the
founder approved the new text.
