# Quality and cost

Use a synthetic, authorized copy of the material. Keep snapshots, answer keys, reports and raw receipts in separate private locations. The Workbench reads an optional result. Opening it never starts a simulation, embedding service or generation request.

## Reproduce a ranking

Use the repository root and a Python environment with the installed knowledge package. Freeze the question and edition, cutoff, permissions, passage IDs, edges, vectors and expected omissions before evaluating a change. This tiny plumbing example uses fixed vectors. It cannot establish real model quality.

```json
{"version":1,"jobs":[{"id":"seat-en","question":"seat count","authorized":["p"],"passages":[{"evidence_id":"p","excerpt":"five seats","declared_page":2}],"edges":[],"vectors":{"seat count":[1,0],"five seats":[1,0]}}]}
```

Save as snapshot.json. Obtain the digest once at freeze time and retain it separately. Reuse that digest for every matched run.

```sh
python -c "import json; from tools.score_research import fingerprint; print(fingerprint(json.load(open('snapshot.json',encoding='utf8'))))"
python -m tools.run_research_measurement rank snapshot.json SNAPSHOT_DIGEST attempts.jsonl
```

The runner requires the exact authorized population, rejects duplicate IDs and checks cited edge endpoints against the approved evidence IDs. Only include edges whose originating evidence is available in this view. A snapshot is inert. It cannot check current grants or retrieve missing passages. Review access before producing it. Keep separate snapshots for different views. The runner compares lexical, embedding, graph and hybrid ranks on materialized candidates. It records failed and refused attempts in order. Output paths must be new. Check every status even after a successful process exit.

For independent scoring, supply the frozen corpus, separate key and run envelope illustrated in [the scorer tests](../tests/test_score_research.py). Bind the envelope to both fingerprints. Use the observed ID, status and rankings of each row. Denial checks need a separate no-disclosure and no-effect observation. A model abstention or a broken relationship needs evidence from the answer or traversal. Do not award either from an empty ranking.

```sh
python -m tools.score_research corpus.json answers.json observed.json scores.json
```

Track first attempts, repeats, corrections and holdout separately. Keep missing rows in the denominator. An exact hit is distinct from finding every required passage or using it correctly. Pair timings only when workload, hardware, profile, component versions and clocks match. Use [measure_research](../tools/measure_research.py) to record spans, timing and available resource samples. Process-tree sampling requires psutil. Record stores outside that tree independently. A missing measurement stays unknown. A charge estimate overlaps its reservation until billing is reconciled.

## Review and save

Prepare an aggregate from the reviewed receipts using [the version 1 schema](../backend/app/services/quality_results.py) and [example](../backend/tests/test_quality_results.py). Use actual baseline and candidate commits, workload and hardware digests, measured metrics and every attempted operation. Keep unavailable fields null. Include only opaque evidence references. Keep free text, credentials, raw model outputs and original files outside this record. The local profile uses a null generation model. The hosted profile accepts only deepseek-flash.

```sh
python -m tools.run_research_measurement seal result.json PROJECT_REVISION private-record.json
```

Use the current 64-character project revision. Set NEXAWEAVE_QUALITY_FILE to the absolute regular file path and NEXAWEAVE_QUALITY_SHA256 to the printed envelope digest in the read host configuration. Restart the read host. In the connected Workbench open **Quality and cost** for the overview. Switch to Advanced to compare measures, attempts and available receipt links. Use Tab to reach the table and arrow keys to scroll. Escape returns to the opening control.

The JSON download contains the reviewed result. Its digest differs from the project-bound envelope. The Markdown file includes that result digest and has its own file digest. Compare the delivered bytes with the displayed SHA-256. A changed project revision, revoked access or changed file requires a new authorized read. Never substitute an old file after refusal.

To disable the view's data, unset both variables and restart the host. No schema migration is needed. Preserve previous measurements and unsettled spend records.
