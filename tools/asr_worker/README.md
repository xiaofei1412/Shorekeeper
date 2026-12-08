# M05B2A 本地转写组件

在 Windows x64 上用独立的 CPython 3.12 环境运行。锁文件包含 FunASR 1.4.29、PyTorch/torchaudio 2.7.1 CPU 版、NumPy 1.26.4 和传递依赖。工作台通过本地进程管道传送一段录音，模型以 4 个 CPU 线程处理。录音按钮定义每一段的起止点。转写默认使用语言自动识别和逆文本标准化。

## 准备

在任务工作树根目录运行以下 PowerShell 命令。请将 `$asrLocal` 指向本机项目的私有 `local` 目录，并按本机实际安装位置调整 `$asrUv`、`$asrBasePython`。锁文件已在 uv 0.13.8 与 CPython 3.12.16 下验证。

```powershell
$asrLocal = 'E:/守岸人/local'
$asrUv = Join-Path $asrLocal 'tools/uv/uv.exe'
$asrBasePython = Join-Path $asrLocal 'tools/python/cpython-3.12.16-windows-x86_64-none/python.exe'
$asrVenv = Join-Path $asrLocal 'envs/asr-M05B2A'
$env:UV_CACHE_DIR = Join-Path $asrLocal 'cache/uv-asr-M05B2A'
& $asrUv venv --python $asrBasePython $asrVenv
if ($LASTEXITCODE) { throw 'ASR environment creation failed' }
$asrPython = Join-Path $asrVenv 'Scripts/python.exe'
& $asrUv pip sync --require-hashes --python $asrPython tools/asr_worker/requirements.lock.txt
if ($LASTEXITCODE) { throw 'ASR dependency installation failed' }

$asrModel = Get-Content -Raw -LiteralPath tools/asr_worker/model.json | ConvertFrom-Json
$asrModelDir = Join-Path $asrLocal "models/asr/SenseVoiceSmall-$($asrModel.revision)"
New-Item -ItemType Directory -Force -Path $asrModelDir | Out-Null
foreach ($asrEntry in $asrModel.sha256.PSObject.Properties) {
    $asrFilePath = Join-Path $asrModelDir $asrEntry.Name
    $asrUrl = "https://huggingface.co/$($asrModel.repository)/resolve/$($asrModel.revision)/$($asrEntry.Name)"
    curl.exe --fail --location --retry 2 --max-time 600 $asrUrl -o $asrFilePath
    if ($LASTEXITCODE -or (Get-FileHash -LiteralPath $asrFilePath).Hash -ine $asrEntry.Value) {
        throw "ASR model download or checksum failed: $($asrEntry.Name)"
    }
}
```

权重下载约 936 MB。工作台部署使用上面的 `$asrPython` 和 `$asrModelDir`，配置方法见[桌面运行说明](../../apps/desktop/README.md)。[固定模型版本](https://huggingface.co/FunAudioLLM/SenseVoiceSmall/tree/3847d57b6bdf2dd8875cb1508d2af43d80a16bf7) · [模型许可](https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE) · [FunASR 本地加载](https://funasr.com/en/docs/installation.html)

## 运行与验证

```powershell
& $asrPython -B -m unittest discover -s tools/asr_worker -p 'test_*.py'
& $asrPython -I -B -u tools/asr_worker/worker.py --model-dir $asrModelDir
```

第二条命令在模型加载后输出 `{"ready": true}` 并等待输入，可用 Ctrl+C 退出。每行输入为同一轮录音的 UUID `id` 和 Base64 编码的 `audio`，格式为 16 kHz 单声道、16 位 PCM WAV，最多 30 秒和 960,044 字节。输出携带同一个 `id` 以及 `text` 或 `error`。每次启动都核对五个模型文件的 SHA-256。SentencePiece 的 Windows 文件接口读取中文路径失败，本组件通过 Python 读取同一份已核对的分词模型字节，再由 SentencePiece 解析。

运行时使用本地权重、关闭更新检查与远程代码，屏蔽 Python 网络访问，录音和转写通过内存与进程管道传递。第三方诊断输出不保存。
