# File contracts

Every agent reads and writes JSON in the run directory. Write **valid JSON** (UTF-8, double quotes, no comments, no trailing commas) with the Write tool, then confirm it parses:

```bash
python3 -c "import json,sys; json.load(open(sys.argv[1]))" <file>
```

Leave optional fields out, or set them to `null`. Do not invent values to fill them. Dates use `YYYY-MM-DD`, or `YYYY-MM` or `YYYY` when that is all the source gives.

**No commentary fields.** Don't add notes, verdicts, confidence ratings or explanations beyond what each schema asks for. The brief is meant to stay lean.

---

## brief.json (written by `arx.py init` and `arx.py position`; read-only for agents)

```json
{
  "topic": "Should cities abolish parking minimums?",
  "format": "op-ed",                  // "op-ed" | "article" | "research-paper"
  "target_words": 800,
  "source_count": 6,
  "citation_style": "chicago",        // "apa" | "mla" | "chicago" | "harvard" | "ieee"
  "audience": "general readers of a major newspaper",
  "angle": null,
  "models": "opus",                   // "opus" | "balanced" (Link Checker, Readers, Verifier on Sonnet)
  "position": {                        // null until the user picks a view
    "id": "P2",                        // "P#" | "balanced" | "custom"
    "name": "Repeal frees housing",
    "summary": "…",
    "arguments": ["…"]
  },
  "created": "2026-12-11",
  "slug": "should-cities-abolish-parking-minimums",
  "run_dir": "/abs/path/research/2026-12-11-should-cities-abolish-parking-minimums"
}
```

---

## overview.json (written by ① Overview): uncited

```json
{
  "question": "The decision in one line: should US cities drop rules that force new buildings to include parking?",
  "background": "≤120 words of plain context: what it is, what's happening now, why it matters.",
  "stakes": ["Who or what is affected, 2–4 short bullets"],
  "perspectives": [
    {
      "id": "P1",                       // P1, P2, … in order
      "name": "Repeal frees housing",   // ≤ 6 words; becomes a choice the user clicks
      "holders": "Housing economists, YIMBY groups, some mayors",
      "summary": "2–3 sentences stating the view in its strongest form.",
      "arguments": ["2–4 short arguments its advocates make"],
      "pressure_point": "One sentence: the hardest question this view has to answer."
    }
  ],
  "open_questions": ["What nobody yet knows, 2–4 bullets"]
}
```

Rules: 2–5 perspectives, mutually distinct, each in the voice of its best advocate. **No citations of any kind**: no URLs, no `[1]`, no "(Author, 2024)", no "according to X". Numbers are allowed only when they are widely known orders of magnitude.

---

## sources.json (written by ② Scout)

```json
{
  "search_log": [{"query": "…", "notes": "…"}],
  "sources": [
    {
      "id": "S1",
      "title": "…",
      "url": "https://…",
      "publisher": "…",
      "authors": ["First Last"],     // people as "First Last"; an organisation as one string; [] if none
      "published": "2020-04",
      "type": "peer-reviewed",       // peer-reviewed | government | report | dataset | news | analysis | opinion | book | other
      "stance": "supports",          // toward the chosen position: supports | challenges | neutral | mixed
      "why": "Which point or rebuttal it supplies numbers for.",
      "access": "open",              // open | partial
      "doi": null,                   // optional
      "venue": null                  // optional: journal or book title when it differs from publisher
    }
  ],
  "reserves": [ { "id": "R1", "…": "same fields" } ],
  "coverage_notes": "One or two lines."
}
```

Rules: exactly `source_count` sources, `S1…Sn`. Reserves `R1…Rk`, k = ceil(n/2), at least 3. Every URL is `http(s)`.

After ③ Link Checker runs, `sources.json` is the cleaned list. The scout's original is kept as `sources.scout.json`.

---

## probe.json (written by `arx.py probe`) and linkcheck.json (written by ③ Link Checker)

`probe.json` holds, for each URL: `status`, `final_url`, `redirects`, `page_title`, `signals` and `suspect`. `signals` can include `http-4xx`, `http-5xx`, `dns-or-connect-error`, `timeout`, `soft-404-text`, `redirected-to-root`, `redirected-off-domain`, `parked-domain`, `login-or-paywall`, `tiny-page`, `bot-blocked`, and `ua-retry` (succeeded only with an honest bot user agent; informational).

```json
{
  "checked": "2026-12-11",
  "results": [
    {"id": "S3", "url": "https://original…", "verdict": "soft-404", "action": "replaced", "new_url": null, "replaced_with": "R2"}
  ]
}
```

`verdict`: live | dead | soft-404 | moved | paywalled | mismatch | bot-blocked-but-live.
`action`: kept | url-updated | replaced.
`linkcheck.json` is internal: it never appears in the brief. When `arx.py probe --auto` finds every source slot clean, the script writes it itself with `"auto": true` and no agent runs.

---

## cache/ (written by `arx.py fetch`)

`cache/<id>.txt` holds each source's text, one paragraph per line, so `P<n>` from `arx.py stats` is line n. PDFs are also kept as `cache/<id>.pdf`. `cache/index.json` records, for each id: `ok`, `kind` (html | pdf), `via` (direct | archive), `paragraphs`, `chars` or a `reason` when the download failed. Every agent after the link check reads sources from here, not the web.

## quotecheck.json (written by `arx.py quotecheck`)

```json
{"pass": ["S1-C1", "…"], "fail": [{"id": "S2-C4", "why": "figure digits not in quote"}], "nocache": ["S6-C2"]}
```

A claim passes when its quote appears in the cached source (tolerating ellipses and PDF line noise) and contains the figure's digits. The Verifier checks only failures, cache misses and the top headline stats. It is internal.

---

## notes-A.json / notes-B.json (written by ④ / ⑤ Readers)

Quotes are copied character-for-character from `cache/<id>.txt`; `arx.py quotecheck` matches them by script.

```json
{
  "reader": "A",
  "notes": [
    {
      "source_id": "S1",
      "status": "read",                // read | replaced | unreadable
      "replacement": null,             // if replaced: the full reserve object
      "reserve_id": null,
      "metadata_fixes": {"published": "2020-03-14"},   // optional
      "summary": "One sentence: what this source is.",
      "claims": [
        {
          "id": "S1-C1",               // <source_id>-C<k>
          "text": "Renters with a bundled garage space pay about 17% more rent (US, 2011 survey data).",  // ≤ 30 words, self-contained
          "figure": "17%",             // the number itself, short: "17%", "$1,700/yr", "1 in 4", "116 cities"
          "quote": "verbatim supporting excerpt, ≤ 50 words",   // for the verifier; never printed
          "location": "p. 4, Table 2",
          "kind": "statistic",         // statistic | finding | fact | expert-view
          "importance": 3              // 3 = load-bearing, 2 = useful, 1 = colour
        }
      ]
    }
  ]
}
```

Rules: one note per assigned source. Use 3–8 claims per readable source, and **mostly statistics**. Claim IDs always use the slot ID (`S1-C…`), even when the source was replaced. An `unreadable` note has `claims: []`.

---

## points.json (written by ⑥ Point Builder)

```json
{
  "position": "One sentence: the stance the brief supports (or the scope, if balanced).",
  "headline_stats": ["S1-C1", "S4-C2", "S6-C1"],   // the 3–6 strongest numbers overall
  "points": [
    {
      "title": "Renters pay for parking they don't use",   // ≤ 10 words
      "overview": "Two or three plain sentences: the point and why it matters. Not an argument written out; a summary the writer can build on.",
      "stats": ["S1-C1", "S2-C3"]                        // 1–4 claim IDs, strongest first
    }
  ],
  "pushback": [
    {"objection": "Neighbors will lose street parking.", "answer": "One or two sentences.", "stats": ["S5-C1"]}
  ]
}
```

Rules: the number of points follows `references/formats.md`. Every ID exists in the notes. Keep overviews to 70 words or fewer, and 1–3 pushback items. Don't include hooks, word budgets, transitions or writing advice.

---

## verify.json (written by ⑦ Verifier)

```json
{
  "checked": "2026-12-11",
  "drop": ["S5-C1"],
  "fix": {
    "S2-C3": {"text": "Corrected claim text, ≤ 30 words.", "figure": "18%"}
  }
}
```

Rules: list only the claims that must change. A claim that checks out is not mentioned. `drop` removes a claim from the brief. `fix` replaces its text, and its figure if one is given. **No other keys, and no notes, reasons or verdicts.**
