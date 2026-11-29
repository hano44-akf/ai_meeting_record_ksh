"""Build a self-contained Windows transfer ZIP from verified local components."""

import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from meeting_recorder import __version__

ROOT = Path(__file__).resolve().parent.parent
APP = "AI-Meeting-Recorder"
NEMO_RELEASE = "nemo-speech-0.2.0-windows-x86_64-cpu"
NEMOTRON_REVISION = "f667ed73aee57d40cc39428eb768b4fd87a0a29e"
NEMOTRON_GGUF = "Nemotron-3-Diarization.q8_0.gguf"
NEMOTRON_SHA = "08456d9e22cd9a323c0364d98375f3746d6e68507ebb705cd46438c534c7a3a1"

GUIDE = """AI 회의 기록 — Windows 휴대용 시험판

1. 이 ZIP을 대상 Windows 11 64비트 PC로 옮깁니다.
2. 파일 탐색기에서 ZIP을 마우스 오른쪽 버튼으로 눌러 '모두 압축 풀기'를 선택합니다.
3. 압축을 푼 폴더에서 Run.cmd를 실행합니다.
   또는 AI-Meeting-Recorder 폴더 안의 AI-Meeting-Recorder.exe를 실행합니다.
   실행 파일을 옮겨야 하면 폴더 전체를 함께 옮기세요.
4. 녹음 전에 참여자에게 알리고, PC 소리나 마이크를 선택한 다음 녹음 시작을 누릅니다.

Python, 모델 다운로드, 로그인은 필요 없습니다. 앱과 모델은 로컬에 있습니다.
기본 '자동 · GPU 우선' 설정은 호환 NVIDIA 드라이버가 있으면 Turbo를 GPU에서 사용합니다.
GPU를 사용할 수 없으면 CPU로 녹음 중 자막과 종료 후 인식을 처리하므로 더 걸릴 수 있습니다.
CPU에는 최신 x64 명령 집합 지원이 필요합니다. 다른 PC에서 실제 속도는 달라질 수 있습니다.

회의 파일 기본 저장 위치는 사용자 홈의 AI-Meeting-Recordings입니다.
기존에 사용하던 PC의 저장 위치와 설정은 이 ZIP에 들어 있지 않습니다.
이전 설치의 잘못된 모델 경로 때문에 자막을 못 쓰면 설정에서 Whisper 모델 폴더를 비우세요.
화자 번호는 임시 추정입니다. 녹음 종료 후 '최종 회의록' 탭에서 확인하세요.
"""


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def choose_files():
    dist = ROOT / "dist" / APP
    runtime = ROOT / ".local-runtime"
    models = ROOT / "models"
    for name in (
        "AI-Meeting-Recorder.exe",
        "Diagnose.cmd",
        "README.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES",
    ):
        yield dist / name, f"{APP}/{name}"
    for name in ("_internal", "licenses"):
        directory = dist / name
        if not directory.is_dir():
            raise FileNotFoundError(directory)
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                yield path, f"{APP}/{path.relative_to(dist).as_posix()}"

    for name in ("large-v3-turbo", "small"):
        directory = models / name
        manifest_path = directory / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = manifest["sha256"]
        required = {"model.bin", "tokenizer.json", "config.json"}
        if name == "large-v3-turbo":
            required.add("preprocessor_config.json")
        if not required <= files.keys():
            raise ValueError(f"Missing Whisper components: {name}")
        yield manifest_path, f"{APP}/models/{name}/manifest.json"
        for filename, expected in files.items():
            if "/" in filename or "\\" in filename or filename in (".", ".."):
                raise ValueError("Invalid model artifact name")
            path = directory / filename
            if sha256(path) != expected:
                raise ValueError(f"Unexpected SHA-256: {name}/{filename}")
            yield path, f"{APP}/models/{name}/{filename}"

    model = (
        models
        / "nemotron"
        / "nvidia"
        / "Nemotron-3-Diarization"
        / NEMOTRON_REVISION
        / NEMOTRON_GGUF
    )
    if sha256(model) != NEMOTRON_SHA:
        raise ValueError("Unexpected Nemotron SHA-256")
    yield model, f"{APP}/models/nemotron/{NEMOTRON_GGUF}"
    nemo = runtime / "nemo" / NEMO_RELEASE
    if not (nemo / "bin" / "nemo_speech_asr_c.dll").is_file():
        raise FileNotFoundError(nemo)
    for branch in ("bin", "share"):
        for path in sorted((nemo / branch).rglob("*")):
            if path.is_file():
                yield path, f"{APP}/runtime/nemo/{path.relative_to(nemo).as_posix()}"
    for name in ("cublas64_12.dll", "cublasLt64_12.dll"):
        yield (
            runtime / "nvidia" / "cublas" / "bin" / name,
            f"{APP}/runtime/nvidia/cublas/bin/{name}",
        )
    cudnn = runtime / "nvidia" / "cudnn" / "bin"
    if not (cudnn / "cudnn64_9.dll").is_file():
        raise FileNotFoundError(cudnn)
    for path in sorted(cudnn.glob("cudnn*.dll")):
        yield path, f"{APP}/runtime/nvidia/cudnn/bin/{path.name}"
    for name in ("nvidia_cublas_cu12-12.6.4.1", "nvidia_cudnn_cu12-9.6.0.74"):
        yield (
            runtime / f"{name}.dist-info" / "License.txt",
            f"{APP}/licenses/{name}.txt",
        )
    for name in (
        "Whisper-LICENSE.txt",
        "OpenMDW-1.1-LICENSE.txt",
        "Nemotron-3-MODEL-CARD.md",
        "cuDNN-9.6-SLA.html",
    ):
        yield runtime / "portable-notices" / name, f"{APP}/licenses/{name}"


def main():
    output = ROOT / "dist" / f"{APP}-{__version__}-Portable-Win64.zip"
    temporary = output.with_suffix(".zip.part")
    files = list(choose_files())
    try:
        with ZipFile(
            temporary, "w", compression=ZIP_DEFLATED, compresslevel=1
        ) as archive:
            for path, name in files:
                archive.write(path, name)
            archive.writestr("먼저 읽기.txt", GUIDE.encode("utf-8-sig"))
            archive.writestr(
                "Run.cmd",
                '@echo off\r\nstart "" "%~dp0AI-Meeting-Recorder\\AI-Meeting-Recorder.exe"\r\n',
            )
        with ZipFile(temporary) as archive:
            if damaged := archive.testzip():
                raise ValueError(f"ZIP validation failed: {damaged}")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    print(output)
    print(f"Bytes: {output.stat().st_size:,}")
    print(f"SHA-256: {sha256(output)}")


if __name__ == "__main__":
    main()
