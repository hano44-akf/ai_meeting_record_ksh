# 휴대용 패키지 준비

Windows x64 개발 PC에서 빌드한다. 아래 디렉터리에 공식 파일을 준비한다. 이 단계만 네트워크가 필요하다.

- `models/large-v3-turbo`, `models/small`: `scripts/prepare_model.py`로 내려받고 저장한 SHA-256 목록을 보관한다.
- `.local-runtime/nemo/nemo-speech-0.2.0-windows-x86_64-cpu`: [NVIDIA 릴리스](https://github.com/NVIDIA/NeMo-Speech.cpp/releases/tag/v0.2.0)의 Windows CPU ZIP을 풀고 `bin`과 `share`를 유지한다. ZIP의 SHA-256은 `82c80451086e86194aba9af19f800da77cd66d1c28d993d0efceffd6cdb49bb8`이다.
- `models/nemotron`: 준비용 셸에서 `NEMO_SPEECH_MODEL_DIR`을 이 폴더의 절대 경로로 정하고, 위에서 푼 `nemo-speech.exe pull nemotron-diar`를 한 번 실행한다. 고정 모델의 SHA-256은 패키지 도구에서 다시 확인한다.
- `.local-runtime/nvidia`와 인접한 배포 메타데이터: [README](./README.md)의 고정 버전 cuBLAS/cuDNN 준비 명령을 사용한다. 휴대용 ZIP에는 사용하는 Windows 런타임 DLL과 고지만 넣는다.
- `.local-runtime/portable-notices`: 다음 파일을 각각 공식 출처에서 내려받는다.
  - `Whisper-LICENSE.txt` — [Whisper MIT 라이선스](https://raw.githubusercontent.com/openai/whisper/main/LICENSE)
  - `OpenMDW-1.1-LICENSE.txt` — [OpenMDW 1.1 전문](https://raw.githubusercontent.com/NVIDIA/cosmos/main/LICENSE)
  - `Nemotron-3-MODEL-CARD.md` — [고정 버전 모델 카드](https://huggingface.co/nvidia/Nemotron-3-Diarization/raw/f667ed73aee57d40cc39428eb768b4fd87a0a29e/README.md)
  - `cuDNN-9.6-SLA.html` — [NVIDIA cuDNN 9.6 SLA](https://docs.nvidia.com/deeplearning/cudnn/backend/v9.6.0/reference/eula.html)

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build.ps1
.venv\Scripts\python.exe -m scripts.package_portable
```

결과 ZIP은 GitHub에 올리지 않는다. 기존 회의 폴더나 개인 설정을 넣지 않는다. 다른 사용 환경으로 배포하기 전에는 사용 권한과 조직 정책을 확인한다.
