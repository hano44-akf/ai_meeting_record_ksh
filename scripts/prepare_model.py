"""Prepare a local Whisper model on a computer with internet access."""

import argparse
import hashlib
import json
from pathlib import Path

MODEL_IDS = {
    "tiny": ("Systran/faster-whisper-tiny", "d90ca5fe260221311c53c58e660288d3deb8d356"),
    "small": (
        "Systran/faster-whisper-small",
        "536b0662742c02347bc0e980a01041f333bce120",
    ),
    "large-v3-turbo": (
        "h2oai/faster-whisper-large-v3-turbo",
        "0d50161d23807098c6b7ed53bbb70c7ce02702b9",
    ),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=MODEL_IDS, nargs="?", default="large-v3-turbo")
    parser.add_argument("--directory", type=Path, default=Path("models"))
    parser.add_argument("--revision", help="Optional Hugging Face commit SHA")
    args = parser.parse_args()
    from huggingface_hub import model_info, snapshot_download

    repo, pinned = MODEL_IDS[args.model]
    info = model_info(repo, revision=args.revision or pinned, token=False)
    revision = info.sha
    if not revision:
        raise RuntimeError("Model revision could not be resolved.")
    destination = args.directory / args.model
    snapshot_download(
        repo_id=repo,
        revision=revision,
        local_dir=destination,
        token=False,
        allow_patterns=["*.json", "model.bin", "vocabulary.*", "README.md", "LICENSE*"],
    )
    manifest = {
        "repository": repo,
        "revision": revision,
        "license": getattr(info.card_data, "license", None),
        "sha256": {},
    }
    for path in sorted(destination.iterdir()):
        if path.is_file() and path.name != "manifest.json":
            with path.open("rb") as f:
                manifest["sha256"][path.name] = hashlib.file_digest(
                    f, "sha256"
                ).hexdigest()
    required = {"config.json", "tokenizer.json", "model.bin"}
    if args.model == "large-v3-turbo":
        required.add("preprocessor_config.json")
    if required - manifest["sha256"].keys():
        raise RuntimeError("Model files are missing.")
    (destination / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    print(destination.resolve())


if __name__ == "__main__":
    main()
