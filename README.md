# Clausework Lab · Regulatory Change & Compliance Copilot

**When a circular changes, which policy needs editing, which control still falls short, and who signs off?** Clausework pairs each proposed change with its source clause and the internal rule it affects. Compliance reviews the wording; the responsible officer signs the same revision before it reaches employees.

**[Open the three-minute demo →](https://goldsharon.github.io/AI_Regulate_/)** · [Inspect a LangWatch trace](#inside-a-langwatch-trace) · [Run locally](#run-locally)

[![Clausework dashboard with the review pipeline, RBI, SEBI and IRDAI workspaces, and the cross-regulator review queue](docs/images/dashboard.png)](https://goldsharon.github.io/AI_Regulate_/)

The public demo is a **read-only tour** with real screenshots of fictional cases. No account, key, or database connection is needed. Uploads, approvals, model calls, and scans run only in the local application.

## Follow one change

| Stop | What to open | What to check |
| --- | --- | --- |
| **1 · Read the circular** | [Fictional RBI PDF, §1.1](data/circulars/rbi-refunds.pdf) | The clause calls for a refund within **two business days**, without a complaint. The [baseline handbook](data/handbook.csv) instead says five days after a complaint. |
| **2 · Review the finding** | [Officer’s decision and source evidence](docs/images/officer-review.png) | Compare the quoted clause with the proposed edit. The [Refund Desk control](data/controls.csv) is a separate implementation gap: changing the policy does not fix the queue. |
| **3 · Read the result** | [Published handbook](docs/images/published-policy.png) | The approved wording appears in `HB-RBI-01`, version 2. A draft, rejection, or first sign-off alone does not replace the employee policy. |

| Officer’s evidence view | Employee’s published handbook |
| :--- | :--- |
| [![Officer finding with the published decision and source evidence](docs/images/officer-review.png)](docs/images/officer-review.png) | [![RBI handbook open to the approved failed-transfer refund policy](docs/images/published-policy.png)](docs/images/published-policy.png) |

**Try the other workspaces:** the [SEBI sample](data/circulars/sebi-confirmations.pdf) includes a withdrawn requirement; the [IRDAI sample](data/circulars/irdai-claims.pdf) distinguishes a correct policy from a control that still needs work. All three PDFs are fictional, not regulator-issued guidance.

## Inside a LangWatch trace

[![LangWatch waterfall: assistant.ask spans 7.9 seconds, with pgvector retrieval and a nested embedding call, followed by generation and verification](docs/images/langwatch-waterfall.png)](docs/images/langwatch-waterfall.png)

In this recorded handbook turn, **retrieval took 1.9 s**, including the **1.8 s embedding** call. Generation and verification each took about **3.0 s**. The waterfall shows which operations ran and in what order. It does **not** establish that an answer was correct.

[![Separate scored handbook response: published RBI policy v2, retrieval relevance 0.20, faithfulness and answer quality 1.00, weighted RAG score 0.60](docs/images/handbook-answer.png)](docs/images/handbook-answer.png)

**How to read the score:** this separate answer cited the right rule, but some retrieved passages were irrelevant. DeepEval retrieval relevance (`0.20`) contributes 50%; Ragas faithfulness (`1.00`) and DeepEval answer quality (`1.00`) contribute 25% each. The result is **0.60/1.00**, not a 60% probability of legal correctness. Missing metrics produce no overall score; the grounding gate and officer approval are separate checks.

## Architecture

[![Regulatory change workflow from ingestion to review and publication](docs/diagrams/01%20-%20Regulatory%20change.png)](docs/diagrams/01%20-%20Regulatory%20change.png)

**React + Tailwind** for the workspaces, **FastAPI + Uvicorn** for intake and review, **PostgreSQL + pgvector** for versioned policy and semantic search, and **OpenTelemetry → LangWatch** for traces. The data scanner compares schema metadata against approved field-and-purpose entries; it never reads customer rows. [Runtime diagram](docs/diagrams/02%20-%20Runtime%20and%20data.png) · [Editable diagrams](docs/diagrams/Clausework%20Lab.drawio)

## Run locally

From the repository root, with **Python 3.11+** (including `venv`), **Node 22+**, and **npm**:

```bash
bash start.sh --sqlite
```

Open `http://127.0.0.1:8078`. This runs the review, publication, and demo scanner workflows **without Docker or a model key**. For live handbook chat, use Docker Compose, configured Azure chat and embedding deployments, and `bash start.sh --azure`. Keep credentials on the server.

[Full operator runbook](RUNBOOK.md) · [Tracing and evaluation setup](RUNBOOK.md#optional-integrations) · [Demo data and checksums](data/README.md)
