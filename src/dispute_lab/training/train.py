"""Fine-tune the reranker on training-split pairs and record what happened.

The objective is pointwise binary relevance (binary cross-entropy): each query
has exactly one relevant document and hand-labelled hard negatives, and the
positive weight offsets their ratio. Validation loss selects the checkpoint.
Held-out cases are never read here.
"""

from __future__ import annotations

import json
import platform
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

from ..environment.store import digest
from ..evaluation.suites import get_suite
from ..retrieval.factory import RERANKER_MODEL, prepare_model_runtime
from .pairs import Pair, build_pairs


def train(config: dict, out_dir: Path, *, command: str = "") -> dict:
    """Run real optimisation and return the training record (also written to ``out_dir``)."""
    prepare_model_runtime()
    import sentence_transformers
    import torch
    from datasets import Dataset
    from sentence_transformers import CrossEncoder
    from sentence_transformers.cross_encoder import CrossEncoderTrainer, CrossEncoderTrainingArguments
    from sentence_transformers.cross_encoder.losses import BinaryCrossEntropyLoss

    torch.set_num_threads(config["threads"])
    negatives = config["negatives_per_positive"]
    pairs = build_pairs("gen-train", negatives_per_positive=negatives, seed=config["seed"])
    if config["train_pairs_limit"]:
        pairs = pairs[: config["train_pairs_limit"]]
    validation = build_pairs("gen-val", negatives_per_positive=negatives, seed=config["seed"])

    def dataset(items: list[Pair]) -> Dataset:
        return Dataset.from_dict(
            {
                "query": [p.query for p in items],
                "document": [p.text for p in items],
                "label": [p.label for p in items],
            }
        )

    revision = RERANKER_MODEL[1] if config["base_model"] == RERANKER_MODEL[0] else None
    model = CrossEncoder(
        config["base_model"], revision=revision, max_length=config["max_length"], device="cpu"
    )
    checkpoints = out_dir / "checkpoints"
    arguments = CrossEncoderTrainingArguments(
        output_dir=str(checkpoints),
        num_train_epochs=config["epochs"],
        max_steps=config["max_steps"] or -1,
        per_device_train_batch_size=config["batch_size"],
        per_device_eval_batch_size=config["batch_size"],
        learning_rate=config["learning_rate"],
        warmup_steps=config["warmup_ratio"],
        eval_strategy="epoch",
        save_strategy="epoch",
        save_total_limit=1,
        save_only_model=True,
        load_best_model_at_end=True,
        metric_for_best_model="eval_loss",
        greater_is_better=False,
        logging_strategy="steps",
        logging_steps=20,
        report_to="none",
        seed=config["seed"],
        use_cpu=True,
        dataloader_num_workers=0,
    )
    trainer = CrossEncoderTrainer(
        model=model,
        args=arguments,
        train_dataset=dataset(pairs),
        eval_dataset=dataset(validation),
        loss=BinaryCrossEntropyLoss(model, pos_weight=torch.tensor(float(negatives))),
    )
    started = time.perf_counter()
    result = trainer.train()
    seconds = time.perf_counter() - started
    model.save_pretrained(str(out_dir / "model"))
    history = [
        {k: round(v, 6) if isinstance(v, float) else v for k, v in entry.items()}
        for entry in trainer.state.log_history
    ]
    shutil.rmtree(checkpoints, ignore_errors=True)

    record = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "command": command,
        "config": config,
        "objective": "binary cross-entropy on (query, document) relevance",
        "base_revision": revision,
        "train_suite_revision": get_suite("gen-train").revision(),
        "validation_suite_revision": get_suite("gen-val").revision(),
        "train_pairs": len(pairs),
        "validation_pairs": len(validation),
        "train_pairs_sha256": digest([[p.query, p.text, p.label] for p in pairs]),
        "optimisation_steps": result.global_step,
        "seconds": round(seconds, 1),
        "selected_checkpoint_step": trainer.state.best_global_step,
        "log_history": history,
        "environment": {
            "python": platform.python_version(),
            "torch": torch.__version__,
            "sentence_transformers": sentence_transformers.__version__,
            "device": "cpu",
            "threads": config["threads"],
        },
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "training_record.json").write_text(
        json.dumps(record, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    return record
