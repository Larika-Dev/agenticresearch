<img src="assets/icon.svg" width="64" height="64" alt="">

# agenticresearch

A Claude Code skill for writers. You give it **a topic, a word count, a source count and (optionally) a citation style**. It first briefs you on the main views, then researches the one you pick. You get back a concise PDF of **statistics and short point overviews** to write your op-ed, article or research paper from.

```
/agenticresearch 800 words, 6 sources, op-ed, Harvard: should cities abolish parking minimums?
/agenticresearch 5000 words, 25 sources, research paper, APA: microplastics in drinking water
/agenticresearch 1200 words, 8 sources, op-ed, balanced: congestion pricing in New York
```

Citation styles: **APA, MLA, Chicago, Harvard, IEEE**. The defaults are APA for papers and Chicago for everything else.

## How it works: up to seven subagents

```
 ① Overview ─▶ overview.pdf ─▶ you pick a view (op-ed)
     ─▶ ② Scout ─▶ probe ─▶ [③ Link Checker, only if a link is flagged] ─▶ fetch (shared cache)
     ─▶ ④ Reader A ┐
        ⑤ Reader B ┴─▶ ⑥ Point Builder ─▶ quotecheck ─▶ ⑦ Verifier (flagged stats only) ─▶ brief PDF
```

1. **Overview:** an uncited, presidential-style briefing. It gives the background, then 2–5 views, each with its arguments, who holds it and its pressure point. For an op-ed, you pick the view to argue. Articles and papers cover every view evenly.
2. **Scout:** finds sources rich in statistics for that view, plus data for the pushback.
3. **Link Checker:** an HTTP probe weeds out 404s, dead domains, soft-404 pages, parked domains and paywalls. The agent runs only when the probe flags a source, and swaps in live reserves.
4. **Readers (×2):** extract statistics in parallel from a shared cache. Each source is downloaded once (HTML or PDF, with an archive.org fallback).
5. **Point Builder:** writes a short menu of points (a title, a two- or three-sentence overview, and the numbers behind it), plus the pushback to expect.
6. **Verifier:** a script first confirms each quote appears in its source and contains the number. The agent then re-checks only what the script flagged, plus the headline stats, and silently fixes or drops anything wrong. The brief carries no fact-check notes or verdicts.

## Token use

Scripts do the mechanical work (link probing, downloading, quote matching), searches are capped, and every agent reads each source from the same cache instead of re-fetching it. By default every agent runs on Opus. Add **`balanced`** to the request to run the Link Checker, Readers and Verifier on Sonnet; the Overview, Scout and Point Builder stay on Opus.

## Output (`./research/<date>-<slug>/`)

- `overview.pdf`: the uncited briefing on the views
- `<slug>.pdf`: the brief, with key numbers, points you can make, pushback to expect and numbered sources
- `brief.md`: the same content in plain text, to draft from

`.claude/skills/agenticresearch/examples/sample-run/` holds a rendered example built from **fictional** data.

## Install

The skill lives in `.claude/skills/agenticresearch/` and works inside this repo. To use it everywhere:

```bash
ln -s "$PWD/.claude/skills/agenticresearch" ~/.claude/skills/agenticresearch
```

It needs Python 3.9+ (standard library only) and Chrome, Chromium, Edge or Brave. `pip install weasyprint` also works.
