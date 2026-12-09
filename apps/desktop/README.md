# 守岸人工作台

工作台接入 M01B 本地文字对话与 M05B1 语音试听。可以发送文字、查看流式回复、停止当前回答并在下次打开时继续阅读已保存的历史。语音区支持生成、播放和保存 WAV。服务状态每次响应后隔约 2 秒刷新。

## Windows 双击启动

首次准备需要 uv、Node.js 22.12.0 或更新版本以及随 Node.js 提供的 npm。在当前源码目录准备核心 Python 3.12 环境及桌面构建。本机的 uv 位于 `local/tools/uv/uv.exe` 时，可用该路径执行下方的 `uv` 命令。

```powershell
uv sync --locked
Push-Location .\apps\desktop
npm.cmd ci
npx.cmd --no install-electron
npm.cmd run build
Pop-Location
```

默认从入口所在源码目录读取以下私有文件。不同源码工作树的 `local/` 独立。

| 文件 | 内容 |
| --- | --- |
| `local/runtime/desktop-config.json` | 参照 `apps/desktop/desktop-config.example.json`，填写 `port` 和相对于配置目录的 `token_file` |
| `local/runtime/core.toml` | 启用文字对话时参照 [核心配置模板](../../configs/core.example.toml)，指定 SQLite 历史库。配置 `[inference]` 启用模型连接，其中端口和模型令牌文件与独立模型进程一致 |
| `local/runtime/tts-config.json` | 启用语音时使用 [M05B1 私有 TTS 配置](../../tasks/M05B1-常驻TTS服务与本地调用.md)，指向既有语音解释器、模型及本地目录 |
| 桌面配置指向的会话令牌文件 | 沿用正式后端生成的会话令牌。首次可按下方双终端方式启动一次后端生成文件，再停止后端。会话令牌与模型令牌各用独立文件 |

使用文字对话时，先在独立终端启动锁定的 Qwen4-35B-A3B 16K 运行时。以下命令在源码根目录准备独立模型令牌并复用本机 M00 的锁定参数，使用核心模板的默认模型端口 18777。若已调整核心配置，同步更新示例中的模型端口和令牌路径。[M01B 启动步骤](../../tasks/M01B-核心推理接入与本地对话.md#启动与复验)

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
& .\.venv\Scripts\python.exe -c "from pathlib import Path; from shorekeeper.config import load_session_token; load_session_token(Path('local/runtime/llama-server.token'))"
$modelRun = Get-Content -Raw -Encoding UTF8 -LiteralPath 'E:\守岸人\local\reports\M00\20261207-coordinator-snapshot-153800\16384\run.json' | ConvertFrom-Json
$modelArgs = [string[]]$modelRun.command[1..($modelRun.command.Length - 1)]
$modelArgs[[array]::IndexOf($modelArgs, '--port') + 1] = '18777'
$modelArgs[[array]::IndexOf($modelArgs, '--api-key-file') + 1] = (Resolve-Path 'local/runtime/llama-server.token').Path
& $modelRun.command[0] @modelArgs
```

模型开始加载后即可双击源码根目录的 `启动工作台.cmd`。

已使用旧版工作台时，更新源码并重新运行 `npm.cmd run build` 即可沿用同一个 CMD 入口。本机只保留 TTS 私有配置时，入口会打开新版工作台并启用语音试听。要单独验证文字链路且本机已有 TTS 配置，可按下方双终端方式启动仅传 `--core-config` 的核心，再打开工作台。两项配置都给双击入口时，启动器会尝试启用两项服务，显存余量与首声另由M05B2验收。

启动器用桌面配置的端口和会话令牌启动后端及工作台。找到私有核心配置时向后端传入 `--core-config`。仅准备 TTS 配置可沿用语音独立模式。仅准备核心配置可使用文字和形象预览，适合在独立工作树中错峰运行。两个配置都在时会分别尝试连接主模型和加载语音模型。关闭工作台会停止入口本次启动的后端及其语音进程。独立启动的主模型在自己的终端按 Ctrl+C 停止。启动期间可在启动器窗口按 Ctrl+C 中断。

已有服务占用端口时，启动器会给出提示。要连接该服务，请保持服务运行，按双终端方式只启动工作台。启动器的后端与工作台日志在当前源码目录的 `local/runtime/desktop-launcher/run-*/`。语音 worker 日志仍位于 TTS 配置的 `log_root`。

独立工作树可以复用已有私有配置和核心环境。构建当前工作树的桌面后，在当前工作树根目录运行下面的命令。核心环境已在当前工作树准备好时，可省去 `SHOREKEEPER_CORE_PYTHON` 设置。

```powershell
$env:SHOREKEEPER_CORE_PYTHON = 'E:\守岸人\.venv\Scripts\python.exe'
$env:SHOREKEEPER_DESKTOP_CONFIG = 'E:\守岸人\local\runtime\desktop-config.json'
# 按需要选择已准备的配置，两个环境变量也可以同时设置。
$env:SHOREKEEPER_CORE_CONFIG = 'E:\守岸人\local\runtime\core.toml'
# $env:SHOREKEEPER_TTS_CONFIG = 'E:\守岸人\local\runtime\tts-config.json'
& '.\启动工作台.cmd'
```

## 双终端手动启动

此方式单独管理服务。关闭工作台窗口会清理客户端订阅和播放。退出独立后端时在服务终端按 Ctrl+C。

先在源根目录用核心 Python 启动服务。以下是本项目 Windows 开发环境的语音独立模式示例。需要文字对话时加 `--core-config 'E:\守岸人\local\runtime\core.toml'`。只使用文字时省略 `--tts-config`。若同一端口的服务已在运行，可直接进入下一步，使用它的现有桌面配置。

```powershell
Set-Location 'E:\守岸人'
$env:PYTHONPATH = (Resolve-Path src).Path
& .\.venv\Scripts\python.exe -B -m shorekeeper --port 8765 --tts-config 'E:\守岸人\local\runtime\tts-config.json' --token-file 'E:\守岸人\local\runtime\session.token'
```

在另一个终端切到已安装依赖并构建的 `apps/desktop`。第一次启动时将模板复制到源根的私有运行目录。已有桌面配置时只需核对端口和令牌文件名。端口与上面的 `--port` 一致，`token_file` 填相对配置文件所在目录的既有文件名。配置中只记录文件位置。

```powershell
$env:SHOREKEEPER_DESKTOP_CONFIG = 'E:\守岸人\local\runtime\desktop-config.json'
if (-not (Test-Path -LiteralPath $env:SHOREKEEPER_DESKTOP_CONFIG)) {
    Copy-Item -LiteralPath .\desktop-config.example.json -Destination $env:SHOREKEEPER_DESKTOP_CONFIG
}
npm.cmd start
```

开发验证可运行 `npm.cmd run typecheck` 和 `npm.cmd test`。窗口加载 Vite 构建后的本地页面。改动后运行 `npm.cmd run build`。

## 按键录音与本地转写

按 [ASR 配置步骤](../../tools/asr_worker/README.md)准备独立 CPU 环境和锁定权重。启动工作台前在同一终端设置以下两个绝对路径，再运行源码根目录的 `启动工作台.cmd`，或在 `apps/desktop` 中运行 `npm.cmd start` 连接已运行的核心。

```powershell
$env:SHOREKEEPER_ASR_PYTHON = '<本地 ASR 环境的 python.exe>'
$env:SHOREKEEPER_ASR_MODEL_DIR = '<本地 SenseVoiceSmall 快照目录>'
```

在聊天中点击「开始录音」，说完后点击「结束录音」。首次转写需要加载模型。文字进入现有草稿后，可以继续编辑并通过「发送」确认。如果转写期间编辑了输入框，可自行将结果插入草稿。录音最长 30 秒。取消录音或切换到语音试听会释放设备、放弃当次仍在录音或转写的输入。原音仅在本轮处理所需的进程内存中传递。核心历史按现有规则保存送出的最终文字和回复。

只检查识别效果时，设置上述两个变量后，可直接在 `apps/desktop` 运行 `npm.cmd start`。这时可以在聊天区录音并阅读草稿，主模型和语音合成都可以关闭。测试下一句前先清空输入框。遇到拒绝权限时，检查 Windows「隐私和安全性」里的麦克风及桌面应用访问权限，并核对系统默认输入设备。

如果 Windows 拒绝录音，在「设置 → 隐私和安全性 → 麦克风」中确认麦克风访问及桌面应用访问权限。没有设备或输入过轻时，检查系统默认输入和音量。撤回上述两个环境变量并重开工作台，即可停用转写，文字聊天和语音试听可以照常使用。

## 自动朗读聊天回复

使用已有的核心和本机 TTS 配置启动工作台，待「主模型」及「语音合成」就绪。每次打开窗口时自动朗读默认关闭。在聊天区打开「自动朗读」，之后通过键盘或确认转写发送的消息，等本轮文字回复保存后即用固定 R1 朗读。超过 1000 字符或语音服务报错时可以继续阅读完整回复。

点击「停止朗读」、关闭开关、开始录音、发送下一条或切到语音试听，会停止当前播放并放弃待播结果。已经提交的整条语音合成可能继续占用服务，等它处理完再生成。语音试听和「保存 WAV」使用试听页当前生成的文件。

如果同机资源不足，可关闭自动朗读先进行文字聊天。需要试听时，先停止自己独立启动的主模型以释放资源，再把要听的回复复制到语音试听页生成。已保存的聊天仍可查看。

## 形象预览

中央窗口展示自制的 3D 测试模型。拖动可环绕，滚轮可缩放，点击「点头」播放一次动作。工作台打开后即可预览，语音服务可单独启动。

语音实际播放时显示「发声中」，状态灯和模型光点会亮起。生成文字对应的音频、等待播放、暂停、结束或播放失败时显示「待机」。

正常执行 `npm.cmd run build` 会生成 `dist/ui/assets/avatar-preview.glb`。模型缺失、无法解码或 WebGL 不可用时，中央区域显示回退提示，语音区仍按服务状态操作。重新构建可恢复缺失或损坏的测试模型。

## 使用

主模型显示「已就绪」后，可以发送文字并查看逐步出现的回答。送出后使用「停止回答」可请求终止当前任务，窗口会根据服务端终态更新。失败或停止后，已接收的用户消息会保留在历史。使用同一核心配置中的数据库重启工作台，可继续读取历史。

等右侧语音合成显示「已就绪」，输入 1–1000 个字符并点击「生成语音」。生成期间可继续查看服务状态。若服务正忙，待当前请求结束后可以手动重试。收到工作台等待超时提示时，服务端可能仍在生成。

播放使用原生音频控件。点击「保存 WAV」可在 Windows 对话框选择新文件名，保存原始 WAV 字节。已有同名文件时请选择其他文件名。开始新一轮生成会清空工作台的上次结果。

主进程使用服务的既有会话令牌连接配置端口上的 `127.0.0.1`，音频经鉴权下载后交给播放器。文字历史由核心保存在配置的私有数据库中。语音试听输入和未保存音频在本窗口会话内使用。
