"""Download local sherpa-onnx Hindi STT (IndicConformer int8) and TTS (Priyamvada hi_IN) models."""
import os
import shutil
import tarfile
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
MODELS_DIR = os.path.join(ROOT, "models")
STT_DIR = os.path.join(MODELS_DIR, "stt_indicconformer_hi")
TTS_DIR = os.path.join(MODELS_DIR, "tts_hi_priyamvada")

STT_FILES = {
    "model.int8-matmul.onnx": "https://huggingface.co/ngiftsun/indicconformer-hi-int8-sherpa/resolve/main/model.int8-matmul.onnx",
    "tokens.txt": "https://huggingface.co/ngiftsun/indicconformer-hi-int8-sherpa/resolve/main/tokens.txt",
}
TTS_ARCHIVE_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-hi_IN-priyamvada-medium.tar.bz2"


def _download(url, dest):
    if os.path.isfile(dest) and os.path.getsize(dest) > 1024:
        print(f"Already exists: {dest}")
        return
    print(f"Downloading {os.path.basename(dest)}...")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    tmp = dest + ".part"
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as out:
        shutil.copyfileobj(r, out, length=1024 * 256)
    os.replace(tmp, dest)
    print(f"Saved: {dest} ({os.path.getsize(dest) // 1024} KB)")


def main():
    os.makedirs(STT_DIR, exist_ok=True)
    os.makedirs(TTS_DIR, exist_ok=True)

    for fname, url in STT_FILES.items():
        _download(url, os.path.join(STT_DIR, fname))

    tts_onnx = os.path.join(TTS_DIR, "hi_IN-priyamvada-medium.onnx")
    if not os.path.isfile(tts_onnx):
        tar_path = os.path.join(MODELS_DIR, "vits-piper-hi_IN-priyamvada-medium.tar.bz2")
        _download(TTS_ARCHIVE_URL, tar_path)
        print("Extracting TTS model...")
        with tarfile.open(tar_path, "r:bz2") as tf:
            for member in tf.getmembers():
                if member.isdir():
                    continue
                # Strip top-level folder vits-piper-hi_IN-priyamvada-medium/
                parts = member.name.split("/", 1)
                rel = parts[1] if len(parts) > 1 else parts[0]
                if not rel:
                    continue
                target = os.path.join(TTS_DIR, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with tf.extractfile(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        os.remove(tar_path)
        print("TTS model extracted to", TTS_DIR)
    else:
        print("Already exists:", tts_onnx)


if __name__ == "__main__":
    main()
