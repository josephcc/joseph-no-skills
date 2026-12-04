"""Scores recogniser replays of a clip of practice 1 against whisper's word timings: how many of the
spoken words each got, and how long after a word ended it first appeared (in its final form).

  ffmpeg -ss 140 -t 90 -i ../demos/practice1-v2/practice1-v2.mkv -vn -ac 1 -ar 16000 clip.wav
  # replay it at 1x through each recogniser (README, "Comparing recognisers"), then:
  python3 support/compare-recognisers.py 88 apple.jsonl analyzer.jsonl

The first argument is how many seconds of the clip to score; set CLIP_START to the clip's start.
"""

import json
import re
import statistics as st
import sys
from difflib import SequenceMatcher
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[2])  # plan/presentations
CLIP_START = 140


def norm(text):
  return [w.replace("'", '') for w in re.findall(r"[a-z0-9']+", text.lower())]


def pct(xs, p):
  xs = sorted(xs)
  return xs[min(len(xs) - 1, int(p * len(xs)))]


def spoken(until):
  out = []
  for w in json.load(open(f'{ROOT}/teleprompter/testdata/practice1-v2-words.json'))[
    'transcription'
  ]:
    a, b = w['offsets']['from'] / 1000 - CLIP_START, w['offsets']['to'] / 1000 - CLIP_START
    if 0 <= a <= until:
      out += [(t, a, b) for t in norm(w['text'])]
  return out


def heard(path):
  """Each word of the final transcript, with when it first appeared (kept across revisions)."""
  stream, cur, task = [], [], None
  for line in open(path):
    e = json.loads(line)
    ws = norm(e['text'])
    fresh = (
      e['task'] != task
      or len(ws) + 3 < len(cur)
      or (len(cur) >= 6 and len(ws) < len(cur) and ws[:1] != [cur[0][0]])
    )
    if fresh:
      stream += cur
      cur = []
      task = e['task']
    new = [(w, e['t']) for w in ws]
    for a, b, n in SequenceMatcher(
      None, [w for w, _ in cur], ws, autojunk=False
    ).get_matching_blocks():
      for k in range(n):
        new[b + k] = cur[a + k]
    cur = new
  return stream + cur


until = float(sys.argv[1])
words = spoken(until)
print(
  f'{"recogniser":<22} {"words right":>12} {"delay: median":>14} {"75%":>6} {"90%":>6}   jargon (amyloid, neuronal, apoptosis)'
)
for path in sys.argv[2:]:
  h = heard(path)
  m = SequenceMatcher(None, [w for w, _ in h], [w[0] for w in words], autojunk=False)
  pairs = [(h[a + k], words[b + k]) for a, b, n in m.get_matching_blocks() for k in range(n)]
  # A common word paired with a later repeat shows a huge "delay"; drop those.
  lags = [s[1] - w[2] for s, w in pairs if -1 < s[1] - w[2] < 4]
  jargon = ' '.join(
    '✓' if j in {w for w, _ in h} else '✗' for j in ['amyloid', 'neuronal', 'apoptosis']
  )
  name = path.split('/')[-1].replace('.jsonl', '')
  print(
    f'{name:<22} {len(pairs):>5}/{len(words):<6} {st.median(lags):>12.2f}s {pct(lags, 0.75):>5.2f}s {pct(lags, 0.9):>5.2f}s   {jargon}'
  )
