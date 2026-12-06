# Code blocks — language highlighting and assistant transcripts

This is a synthetic rendering fixture. Open it in the viewer or export it to PDF to inspect the
same code blocks in both formats. The examples are invented, not excerpts from a model run.

## Ordinary languages and line numbers

Use the language on the fence. Add `start=N` to display source line numbers without adding them
to the copied text. Multiline strings retain their highlighting across numbered lines.

```python start=10
def describe():
    return """First line.
Second line: <tool_call> is literal text here.
"""
```

```json
{
  "name": "read_table",
  "arguments": {
    "axis": "row",
    "rows": [{"id": "r1"}]
  }
}
```

## Mixed assistant messages

An `assistant` fence leaves prose plain and highlights the tool tags and JSON arguments.
It wraps long lines without changing the text. Both forms below use that same fence.

### XML parameters (Qwen style)

```assistant
<think>
I will update one cell with the supplied value.
</think>

<tool_call>
<function=edit_table>
<parameter=axis>
cell
</parameter>
<parameter=cells>
[{"row_id":"r1","col_id":"c2","value":"An & character and literal </parameter> text; a quoted \"word\"."}]
</parameter>
</function>
</tool_call>
```

### JSON body (Hermes style)

```assistant
I will read the first row.
<tool_call>
{"name":"read_table","arguments":{"axis":"row","rows":[{"id":"r1"}]}}
</tool_call>
The next example keeps tag-shaped strings as data:
<tool_call>
{"name":"example","arguments":{"text":"<user-highlight comment=\"demo\">literal</user-highlight>","count":2,"enabled":true,"optional":null}}
</tool_call>
```

### Incomplete output

The renderer preserves incomplete calls. Highlighting is not a syntax validator.

```assistant
<tool_call>
<function=edit_table>
<parameter=cells>
[{"row_id":"r1","value":"unfinished
```

## Tool replies and plain text

### Wrapped JSON tool replies

`json wrap` and `jsonl wrap` retain each original JSON line while wrapping it for display. These
synthetic replies exercise long JSON strings and one-object-per-line retrieval results.

```json wrap
{"execution_status":"ok","updated_row_ids":["r1","r2"],"message":"A long result can contain descriptions, explanations, and evidence. The displayed line wraps at the edge of the code block while copying it preserves this single original JSON line."}
```

```jsonl wrap
{"corpus_id":123,"snippets":[{"text":"The first paper's response contains enough text to wrap across several display lines, while the underlying JSON object remains one line. This is a synthetic example for checking the viewer and the exported PDF."}]}
{"corpus_id":456,"snippets":[{"text":"The next paper starts on its own original line."}]}
```

### Unhighlighted text

Use `text` when no coloring is wanted. An unlabeled or unknown-language fence is also plain.

```text
This <tool_call> tag and {"name":"example"} remain plain text.
```

## Mermaid diagrams

A `mermaid` fence is drawn as a diagram in the viewer, with a **Source** button to flip it back to
what was written. In the PDF export, which renders without a browser, the same fence comes out as
the code block below.

```mermaid
pie showData
  title Where the 30 ended up
  "came back and worked in their own graph" : 4
  "came back, in a graph they did not create" : 2
  "created a graph, did not come back" : 7
  "used it during the symposium only" : 17
```

A diagram too large to draw in the column — taller than a screenful once fitted, or so wide that
fitting it would shrink the labels past reading — stands down to a card and opens in a popup at
full size instead:

```mermaid
flowchart TD
  a1[Corpus IDs] --> b1[S2 metadata] --> c1[Vespa full text] --> d1[Findings v1]
  d1 --> e1[Ontology] --> f1[Findings v2] --> g1[Triplets] --> h1[Causal graph]
  h1 --> i1[Collapse] --> j1[Statement corpus] --> k1[Hypotheses] --> l1[Theory]
  l1 --> m1[Evaluation] --> n1[Ranking] --> o1[Report]
  o1 --> p1[Reviewed] --> q1[Shared] --> r1[Archived]
```

A diagram that does not parse keeps its source, so the author can see what was wrong:

```mermaid
pie
  this is not a pie chart
```
