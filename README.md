# AI Meeting Recorder

한국어 Windows 11 오프라인 회의 기록 도구입니다. 마이크와 PC 출력을 따로 저장하고, 준비된 로컬 Whisper 모델을 연결하면 자막과 키워드 알림을 표시합니다.

## 다른 PC에서 휴대용 패키지 사용

`Portable-Win64.zip`을 대상 Windows x64 PC로 옮기고 **모두 압축 풀기**를 선택한 뒤 **Run.cmd** 또는 폴더 안의 실행 파일을 실행합니다. 패키지는 앱과 로컬 모델, 화자 구분 실행 파일, GPU 런타임을 포함합니다. 새 PC에서 화자 모델 경로를 입력할 필요는 없습니다. 폴더 전체를 함께 보관하세요. 일반 `win-x64.zip`은 앱만 포함합니다.

`python -m scripts.package_portable`은 고정된 로컬 모델과 러닝타임에서 휴대용 ZIP을 만듭니다. 먼저 Windows 빌드를 실행합니다. 모델, 로컬 런타임, 배포 ZIP과 녹음 데이터는 저장소 밖의 배포 대상으로 관리합니다. 디렉터리와 고지 준비는 [휴대용 패키지 준비](./PORTABLE_BUILD.md)를 참고하세요.

## 설치 및 실행

1. Windows x64 패키지 압축을 풉니다. **Install.cmd**를 실행하거나, 풀어 놓은 폴더의 **AI-Meeting-Recorder.exe**를 바로 실행합니다. 실행 파일과 `_internal` 폴더를 함께 보관하세요.
2. 녹음을 시작하기 전에 참여자에게 알려 주세요. 마이크와 PC 소리 중 하나 또는 둘을 선택합니다. PC 소리를 선택하면 해당 장치의 다른 프로그램 소리도 녹음됩니다.
3. **녹음 시작**을 누릅니다. **화면 캡처** 또는 앱 창의 **Ctrl+Shift+S**로 필요할 때 화면을 저장합니다.
4. **녹음 종료** 후 아래에서 **WAV만 / TXT만 / TXT + WAV**를 선택하고 **파일 내보내기**를 누릅니다. 모델이 없으면 WAV만 저장할 수 있습니다. **폴더 열기**에서 결과를 확인합니다.

기본 저장 위치는 사용자 홈 아래의 `AI-Meeting-Recordings`입니다. 녹음이 중단되면 **기존 회의 열기**에서 회의 폴더를 선택하세요. 저장이 끝난 분할 음성은 원음 복구와 재분석을 위해 보관됩니다. 파일을 내보낸 뒤 원음을 보존할 필요가 없으면 해당 회의 폴더의 보관 여부를 직접 결정하세요.

## 오프라인 자막과 화자 분석

모델은 별도로 준비합니다. 인터넷이 되는 Windows PC의 소스 폴더에서 Python 3.12 환경을 준비한 뒤 다음을 실행합니다.

```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup.ps1
.venv\Scripts\python.exe scripts/prepare_model.py large-v3-turbo
```

모델 폴더를 비워 두고 연산 장치를 **자동 · GPU 우선**으로 선택하면, CUDA가 작동할 때 로컬 `large-v3-turbo`를 실시간과 최종본에 사용합니다. CUDA를 사용할 수 없으면 `small`로 초안을 만들고, 두 모델이 모두 준비되어 있으면 녹음 종료 후 `large-v3-turbo`로 전체를 다시 인식합니다. 녹음 후 다른 모델로 다시 인식할 때도 수동 수정은 보존됩니다. 출력된 모델 폴더를 대상 PC에 복사한 다음 **설정 → 음성 인식 → Whisper 모델 폴더**에서 선택하세요. 실행 중 인터넷 연결이나 계정은 필요하지 않습니다. CUDA에는 NVIDIA cuBLAS 12와 cuDNN 9가 필요합니다. Windows의 앱 전용 라이브러리를 준비하려면 인터넷이 되는 개발 PC에서 아래 명령을 실행해 `.local-runtime/nvidia` 폴더를 배포 앱 옆 `runtime/nvidia`로 복사하세요. 앱이 실행 중에 내려받는 파일은 없습니다.

```powershell
python -m uv pip install --target .local-runtime --no-deps nvidia-cublas-cu12==12.6.4.1 nvidia-cudnn-cu12==9.6.0.74
```

CPU 성능에 따라 종료 후 Turbo 검토는 시간이 더 걸릴 수 있습니다.

자막을 얻지 못한 회의는 **기존 회의 열기 → 자막 다시 인식**로 다시 인식할 수 있습니다. 수동으로 수정한 발언은 재처리 후에도 보존됩니다. 한국어 중심, 영어 중심, 구간별 언어 감지 중 선택할 수 있습니다.

종료 후 화자 분석은 [NVIDIA NeMo Speech v0.2.0](https://github.com/NVIDIA/NeMo-Speech.cpp/releases/tag/v0.2.0)의 Windows CPU 실행 파일과 로컬 Nemotron 3 GGUF를 사용합니다. 개발 PC에서 별도로 준비한 실행 파일과 **nemotron-diar** 모델을 설정하면 종료 뒤 자동 구분할 수 있습니다. 저장한 회의는 **기존 회의 열기 → 화자 분석**으로 처리합니다. **최종 회의록** 탭과 TXT는 말이 잠시 멈춘 곳, 문장 끝과 화자 교대에 따라 줄을 나눕니다.

화자 번호는 모델이 추정한 번호이며 실명을 확인하지 않습니다. NeMo Speech v0.2.0의 전체 배포 폴더가 있으면 녹음 중 자막에 임시 화자 번호도 표시합니다. 종료 후 번호는 별도 분석 결과라 임시 번호와 다를 수 있습니다. 음성 인식 자막은 화자 모델을 기다리지 않습니다.

## 진단과 개발

배포 폴더의 **Diagnose.cmd**를 실행하면 사용자 홈에 진단 JSON을 작성해 엽니다. 진단 파일은 기술 정보와 오디오 장치 수만 모으며 회의 폴더를 읽지 않습니다.

```powershell
.venv\Scripts\python.exe main.py
.venv\Scripts\python.exe -m pytest -q
powershell -ExecutionPolicy Bypass -File scripts/build.ps1
```

상세 범위는 [개발 상태](./DEVELOPMENT_STATUS.md), 알려진 한계는 [KNOWN_ISSUES.md](./KNOWN_ISSUES.md)를 참고하세요.
