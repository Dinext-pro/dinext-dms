"""Run with bench --site localhost execute dinext_dms.tests.ai_smoke.run."""

import numpy as np

from dinext_dms import rag_config


def run():
    """Check configured connections with synthetic text only."""
    sample = "The synthetic ledger names cobalt."
    status = {"chat": "unconfigured", "embeddings": "unconfigured", "requests": 0}

    if rag_config.configured():
        vector, = rag_config.embed([sample], rag_config.get_config())
        if not vector.size or not np.isfinite(vector).all():
            raise ValueError("The configured AI service returned an invalid embedding.")
        status.update(embeddings="passed", requests=1, embedding_dimensions=int(vector.size))

    if rag_config.chat_configured():
        schema = {"name": "synthetic_ledger", "schema": {"type": "object", "properties": {
            "cobalt": {"type": "boolean"},
        }, "required": ["cobalt"], "additionalProperties": False}}
        answer = rag_config.complete_json(
            [{"role": "user", "content": f"{sample} Does this ledger name cobalt?"}],
            rag_config.get_chat_config(), schema=schema, max_tokens=64,
        )
        if not isinstance(answer, dict) or answer.get("cobalt") is not True:
            raise ValueError("The configured AI service did not identify the color in the synthetic sample.")
        status["chat"] = "passed"
        status["requests"] += 1
    return status
