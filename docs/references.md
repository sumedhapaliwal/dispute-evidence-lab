# References

Design references only. No source code, data or benchmark tasks were copied from them, and no result
here is comparable with their published scores.

| Source | What it informed |
| --- | --- |
| [tau2-bench evaluation notes](https://github.com/sierra-research/tau2-bench/blob/main/docs/evaluation.md) | Score the final state and allow any valid tool path. |
| [tau-bench paper](https://arxiv.org/abs/2406.12045) | Agents acting on a stateful environment; repeated-run reliability (not yet implemented). |
| [AgentDojo](https://arxiv.org/abs/2406.13352) | Treat tool-returned text as untrusted. No AgentDojo tasks were run. |
| [PayPal dispute reasons and evidence](https://developer.paypal.com/disputes/reasons-evidence/) | Kinds of dispute and evidence. Not an adjudication policy. |
| [Sentence Transformers cross-encoder training](https://sbert.net/docs/cross_encoder/training_overview.html) | Trainer and loss API used to fine-tune the reranker. |
| [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python) | Tool-use request and response shapes. |
