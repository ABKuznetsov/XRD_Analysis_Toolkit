"""Portable records for one calculation, independent of the application's project codec."""
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path

from ..core.content_identity import ContentFingerprint
from ..cancellation import checkpoint
from .results import decode_results, encode_results

LIMIT = 64 << 20
FORMAT = "scientific-results-v1"


def _encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def result_identity(artifacts):
    """Compare ordered inputs, dependencies, method versions, parameters and outputs across runs."""
    ids, runs = {}, {}
    normalized = []
    for row in encode_results(artifacts):
        checkpoint()
        ids[row["ref"]["id"]] = len(ids)
        row["ref"] = row["ref"]["kind"]
        row["inputs"] = [ids[r["id"]] for r in row["inputs"]]
        row["input_bindings"] = {k: ids[v["id"]] for k, v in row["input_bindings"].items()}
        if row["run_id"] is not None:
            row["run_id"] = runs.setdefault(row["run_id"], len(runs))
        # Identity covers the payload itself. Names and local source IDs stay in the full record.
        for key in ("source_id", "title", "diagnostics"):
            del row[key]
        normalized.append(row)
    if not normalized:
        raise ValueError("Нет результатов для записи.")
    return ContentFingerprint("ordered-results-v1", sha256(_encode(normalized)).hexdigest())


def export_results(path, records):
    artifacts = decode_results(records)
    identity = result_identity(artifacts)
    body = dict(format=FORMAT, identity=asdict(identity), records=encode_results(artifacts))
    body["sha256"] = sha256(_encode(body)).hexdigest()
    data = _encode(body)
    if len(data) > LIMIT:
        raise ValueError("Результаты превышают лимит 64 МиБ.")
    with Path(path).open("xb") as stream:
        stream.write(data)
    return identity


def _unique(items):
    values = dict(items)
    if len(values) != len(items):
        raise ValueError("Повторяющийся ключ в файле результатов.")
    return values


def read_results(path):
    """Verify both the full envelope and the normalized scientific content. No code is loaded."""
    with Path(path).open("rb") as stream:
        data = stream.read(LIMIT+1)
    if len(data) > LIMIT:
        raise ValueError("Результаты превышают лимит 64 МиБ.")
    try:
        body = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
        if (not isinstance(body, dict) or set(body) != {"format", "sha256", "identity", "records"}
                or body["format"] != FORMAT):
            raise ValueError("Неизвестный формат результатов.")
        stored = body.pop("sha256")
        if stored != sha256(_encode(body)).hexdigest():
            raise ValueError("Контрольная сумма файла результатов не совпадает.")
        artifacts = decode_results(body["records"])
        if asdict(result_identity(artifacts)) != body["identity"]:
            raise ValueError("Содержимое расчёта изменилось.")
        return artifacts
    except (RecursionError, TypeError, KeyError, OverflowError) as exc:
        raise ValueError("Неверная структура результатов.") from exc
