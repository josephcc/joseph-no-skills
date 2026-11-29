# Drawing the paper's own macros

Read this when a revision colour, a concept chip or an author-note macro shows as plain text in
the viewer. SKILL.md §1 sends you here.

The renderer reads LaTeX itself. Built in:

- xcolor: `\textcolor`, `\color`, `\colorbox`, with colours from the preamble's `\definecolor`
  (HTML, rgb, RGB, gray, cmyk), `\colorlet`, xcolor's names and expressions like `blue!40!black`;
- soul and ulem (`\hl`, `\sout`, `\st`), the changes package (`\added`, `\deleted`, `\replaced`),
  latexdiff (`\DIFadd`, `\DIFdel`, its markers);
- every `\newcommand` with arguments whose body uses only commands it knows, expanded — so
  `\newcommand\rev[1]{{\color{blue}#1}}` draws blue with no help.

What it cannot read for itself it leaves as plain text: a body with `\tikz` in it, a macro made
with `\csname` (a `\defrevision{revone}{...}` generator). For those, after `init`, read the
preamble and write rules into `review.json`:

```json
"macros": {
  "rev": {"color": "#636CC7"}, "revone": {"color": "RevisionOneColor"},
  "cpt": {"style": "chip", "color": "ConceptColor"},
  "triple": {"body": "\\cpt{#1} #2 \\cpt{#3}"},
  "jcnote": {"style": "hide"}
}
```

- `style`: `chip`, `code`, `em`, `b`, `sc`, `u`, `hl`, `struck`, `added`, `plain`, or `hide`
  (drawn not at all).
- `color`: a CSS colour or a colour the preamble defines.
- `body`: a replacement the renderer parses, with `#1`–`#9` filled in.
- `show`: which argument is the text (1-based; default the last). `args`: how many to read, when
  the preamble does not say.

Use the paper's real colours, from its `\definecolor`s, not ones that look close. Then open the
viewer on a page that uses them and look. Author-note macros marked `%TC:macro \x [ignore]` are
drawn as notes without a rule.
