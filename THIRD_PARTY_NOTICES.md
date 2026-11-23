# Third-party notices

This repository contains no copied third-party source code, data or model weights. The optional
`ml` extra downloads the checkpoints listed below at run time.

It depends on the following packages, installed by the package manager and not redistributed here.
Exact versions and transitive dependencies are recorded in `uv.lock`; each keeps its own licence.

| Package | Use | Licence (from package metadata) |
| --- | --- | --- |
| pydantic | typed records and tool arguments | MIT |
| Streamlit | workbench | Apache-2.0 |
| pandas | tables | BSD-3-Clause |
| Plotly | charts | MIT |
| anthropic (optional) | model provider adapter | Apache-2.0 |
| sentence-transformers (optional) | retrieval and training | Apache-2.0 |
| PyTorch (optional) | model runtime | BSD-3-Clause, with bundled Apache-2.0, MIT and other components |
| Transformers, Datasets, Accelerate (optional) | model loading and training | Apache-2.0 |
| FastAPI (optional), Uvicorn (optional) | HTTP API | MIT, BSD-3-Clause |
| httpx (development) | API tests | BSD-3-Clause |
| pytest, Ruff (development) | tests and linting | MIT |
| Playwright (development) | screenshots of the running app | Apache-2.0 |

## Model checkpoints

| Checkpoint | Revision | Licence on the model card |
| --- | --- | --- |
| [cross-encoder/ms-marco-TinyBERT-L2-v2](https://huggingface.co/cross-encoder/ms-marco-TinyBERT-L2-v2) | `81d1926f67cb8eee2c2be17ca9f793c7c3bd20cc` | Apache-2.0 |
| [sentence-transformers/all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) | `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` | Apache-2.0 |

The cross-encoder was pretrained on the MS MARCO passage ranking data, which has its own terms of
use. Check them before using the pretrained or fine-tuned reranker beyond research.
