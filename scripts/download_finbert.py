"""Build-time downloader for pinned ProsusAI/finbert CPU artifacts (CC-BY-NC-SA-4.0).

Downloads ONLY the pinned revision's safetensors weights, tokenizer, config, and model card
(skipping legacy pytorch_model.bin, tf_model.h5, and flax_model.msgpack to keep image size
lean) so the container performs ZERO runtime downloads on Cloud Run.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from huggingface_hub import snapshot_download
from config.news import FINBERT_MODEL, FINBERT_REVISION

ALLOW_PATTERNS = [
    "config.json",
    "model.safetensors",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocab.txt",
    "README.md",
]


def main():
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/models/finbert")
    target.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id=FINBERT_MODEL,
        revision=FINBERT_REVISION,
        local_dir=str(target),
        allow_patterns=ALLOW_PATTERNS,
    )
    required = ("config.json", "model.safetensors", "vocab.txt")
    missing = [name for name in required if not (target / name).is_file()]
    if missing:
        raise RuntimeError(f"Missing required FinBERT artifacts in {target}: {missing}")
    total_mb = sum(p.stat().st_size for p in target.rglob("*") if p.is_file()) / (1024 * 1024)
    print(f"FINBERT_BAKED_OK model={FINBERT_MODEL} rev={FINBERT_REVISION} dir={target} size_mb={total_mb:.1f}")


if __name__ == "__main__":
    main()
