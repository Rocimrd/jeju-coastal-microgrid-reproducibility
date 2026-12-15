# Extended numerical evidence (v1.2.0)

This directory accompanies the electricity–water–hydrogen planning study. It extends, rather than replaces, the earlier published C++ model and results. The root `paper_data/` files retain their v1.1.1 numbering; use `paper_evidence_map.csv` here to locate the evidence for the updated figures and tables.

## Files
- `processed_data/`: exact machine-readable analysis outputs, including the 25-condition demand matrix, 50 simultaneous-service feasibility records, 39 economic-envelope pairs (78 individual envelopes), 55 weighted schedules, 30 sequential-priority stages, 20 equal-service recovery solutions, four matched sensitivity conditions, and selected chronological data.
- `frozen_model/`: the exact Python matrix implementation used for the additional experiments, the original hourly solver input, parameters, and three baseline/archive tables required to import it.
- `raw_evidence/`: 1,284 original files from five execution batches, including 239 compressed full-precision solution vectors, 240 compressed dispatch datasets, 261 solver logs, and 544 run registrations, results, and other records. Failed or superseded attempts are retained for transparency. A saved incumbent is not a certificate of optimality. Infeasible problems do not have a feasible solution vector; see the associated status, log or analytical certificate.
- `witnesses/` and `checks/`: retained common-rating witnesses, supplementary event data witnesses, and numerical recheck tables.
- `archived_runner_sources/`: historical driver source files retained for inspection, with their original internal naming and input assumptions. These are not self-contained execution bundles; some archival dependencies and manifests from the original execution environment are not distributed.
- `source_provenance.csv`: byte-exact SHA-256 and original archive member identifier for each of 1,367 preserved evidence files. Original archive identifiers are provenance labels, not additional files required for the checks.
- `paper_evidence_map.csv`: current figure/table lookup for these evidence sets. Filenames without a directory refer to `processed_data/`; earlier supporting data also remain in the root `paper_data/` and `results/`.

## Verify without optimization
From the repository root, with Python 3 and NumPy, pandas, and SciPy installed:
```bash
python -m pip install -r analysis/revision_2026/frozen_model/requirements.txt
python analysis/revision_2026/verify_revision.py
```
The command verifies byte-exact provenance, reconstructs matrices from recorded model metadata, evaluates stored primal vectors against constraints, checks their independent physical residuals, reconstructs reported summaries, and compares corresponding hourly dispatch CSV data. It also checks selected aggregate tables and three paired common-rating witnesses. It does not solve a new optimization problem, re-prove infeasibility, newly certify global optimality, or promote unresolved attempts. Historical classifications and certificates remain authoritative for reported outcomes. Use the root checksum verification to check the complete archive.

## Optional selected-case rerun
With the licensed CPLEX 22.1.2 Python API installed, choose a single archived numerical attempt from `raw_evidence/` and run:
```bash
python analysis/revision_2026/replay_saved_case.py path/to/attempt/result.json --output /path/to/new/output
```
This invokes the solver and may take up to the originally recorded time limit. The output directory must be new and outside the repository. This convenience command reconstructs a single numerical model with its saved metadata; it is not an automated recreation of every adaptive experiment or of the full historical execution workflow. The original driver source gives the ordering and decision rules. Optimal dispatch can be nonunique.

## Terminology
C1 = fully coupled reference; C2 = feedwater-omitting benchmark; C3 = fixed-capacity re-evaluation with feedwater coupling restored. Codes in raw filenames and CSV headers are historical computational identifiers, not additional physical system types. Costs are in USD unless a column specifies otherwise. For additional experiments, the archived records contain the actual model and objective settings; use these rather than silently substituting parameters for a different case.
