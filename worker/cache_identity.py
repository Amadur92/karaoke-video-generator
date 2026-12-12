"""Content identities and atomic metadata writes for reusable audio artifacts."""

import hashlib
import json
import os
import tempfile


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def alignment_identity(audio, lyrics, model, plain_lines, verify_lrc, separate_vocals,
                       acoustic_text_verification=True, sample_lrc=False):
    sampled = sample_lrc and plain_lines and verify_lrc
    return {
        "schema": 1, "algorithm": "alignment-v2-sampled-v1" if sampled else "alignment-v2",
        "audio_sha256": file_sha256(audio),
        "lyrics_sha256": hashlib.sha256(lyrics.encode("utf-8")).hexdigest(),
        "model": model, "plain_lines": bool(plain_lines),
        "verify_lrc": bool(verify_lrc), "separate_vocals": bool(separate_vocals),
        "acoustic_text_verification": bool(acoustic_text_verification),
    }


def alignment_cache_path(directory, identity):
    key = json.dumps(identity, sort_keys=True).encode("utf-8")
    return os.path.join(directory, hashlib.sha256(key).hexdigest() + ".json")


def read_cached_alignment(path, identity):
    try:
        with open(path, encoding="utf-8") as source:
            entry = json.load(source)
        report = entry["report"]
        timings = entry["timings"]
        if report["cache_identity"] != identity or not isinstance(timings, list) or not timings:
            return None
        if report["timings_sha256"] != timings_digest(timings):
            return None
        return timings, report
    except (OSError, ValueError, KeyError, TypeError):
        return None


def timings_digest(timings):
    # Match atomic_write_json, including platform-specific text file newlines.
    data = json.dumps(timings, ensure_ascii=False, indent=2).replace("\n", os.linesep)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def atomic_write_json(path, payload):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".karaoke-", suffix=".json", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
