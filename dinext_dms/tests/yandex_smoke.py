"""Opt-in, two-request connectivity check. Run with bench --site localhost execute dinext_dms.tests.yandex_smoke.run."""

import numpy as np

from dinext_dms import rag_config


def run():
    if not rag_config.configured():
        return {"status": "unconfigured", "requests": 0}
    config = rag_config.get_config()
    sample = "The synthetic ledger names cobalt."
    vector, = rag_config.embed([sample], config)
    if not vector.size or not np.isfinite(vector).all():
        raise ValueError("Yandex returned an invalid embedding for the synthetic sample")
    schema = {"name": "synthetic_ledger", "schema": {"type": "object", "properties": {
        "cobalt": {"type": "boolean"},
    }, "required": ["cobalt"], "additionalProperties": False}}
    answer = rag_config.complete_json(
        [{"role": "user", "content": f"{sample} Does this ledger name cobalt?"}],
        config, schema=schema, max_tokens=64,
    )
    if answer.get("cobalt") is not True:
        raise ValueError("Yandex did not identify the color in the synthetic sample")
    return {"status": "passed", "requests": 2, "embedding_dimensions": int(vector.size), "chat": True}
