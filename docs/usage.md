# 进阶使用与故障排查

[返回 README](../README.md)

## 只生成确定性基线字幕

```bash
uv run python -m flows.maijev.pipeline \
  input.mp4 \
  runs/example
```

输出：

```text
runs/example/out.srt
```

## 远程来源

`input` 也可以是平台视频 ID 或完整 URL，下载后继续同一流水线。Bilibili 走网页播放器
接口（不需要登录；B 站反爬会拦 yt-dlp 的网页解析，接口失败时才退回 yt-dlp），
不登录时画质一般最高 480p/720p，转写只用音频不受影响；多 P 视频用 `?p=N` 指定分 P。
其他平台走 yt-dlp：

| 平台 | 示例 |
|---|---|
| Bilibili | `BV1ZArvBaEqL` / `https://www.bilibili.com/video/BV1ZArvBaEqL?p=2` |
| TVer | `ep12345` / `https://tver.jp/episodes/ep12345` |
| Abema | `90-979_s1_p123` / `https://abema.tv/video/episode/90-979_s1_p123` |
| YouTube | `v=dQw4w9WgXcQ` / `https://youtu.be/dQw4w9WgXcQ` |

```bash
uv run python -m flows.maijev.pipeline \
  BV1ZArvBaEqL \
  runs/example \
  --translate
```

视频下载到 `runs/example/download/`，来源信息写入 `source_meta.json`。
TVer / Abema 来源还会额外抓取出演者（cast）元数据，作为**权威人名锚点**
直接进 pre-pass（绕过 Jev 分类）——只要流水线检测到 cast 数据，即使没有
`--ocr-json` / `--prepass`，启用翻译时也会自动跑一次 pre-pass 生成词库。

## 可选：视觉上下文支线（OCR → pre-pass → 自动词库）

整条支线是可选的，而且**逐层降级**——有什么凭据就走哪一层：

```text
有 OCR 工具 + Jev 凭据（TypeSafe 或 Cloudflare）：
  ocr.json → Jev 分类筛选（丢弃效果字/对白/噪声）
           → 筛出的实体进 pre-pass

有 OCR、无 Jev 凭据：
  ocr.json → OCR 原文不筛选，直进 pre-pass

无 OCR，仅加 --prepass：
  字幕全文单独进 pre-pass

无 OCR、无 --prepass、也无来源 cast 信息：
  不调用 Jev 或 pre-pass；翻译可复用工作目录中已有的 glossary.md
```

启用词库生成时，终点是一次**纯文本 pre-pass**：Gemini 收到人工词库（作为静态
词库）+ OCR 文字（筛过或原文）+ merge 产出的全部日文行，产出一句话主题和
`glossary.md` 自动词库。每个实体一行，变体归在同一行、右边是译文要用的写法：

```text
【本片主题】……
[人名] 野比のび太 / のび太 / ノビ君 -> 大雄  # 主角
```

`#` 后的说明只给人看，不进翻译 prompt。它代替了逐批的内部预分析——每个翻译
批次注入的是同一份词库，而不是各自猜测写法。字幕合并（merge）阶段不接收 OCR
内容。`PREPASS_PROMPT_PATH` 可以换成仓库外的私有 pre-pass prompt。

`--extract-frames` 抽帧后自动用 PaddleOCR 识别，结果写入 `ocr.json` 再进入上面
的流程。引擎按顺序选用：设置了 `PADDLEOCR_TOKEN`（[AI Studio 访问令牌](https://aistudio.baidu.com/account/accessToken)）
就用托管接口；装了本地识别（`uv sync --extra ocr`，启动脚本默认安装；第一次运行
下载约 130MB 模型）就在本机跑；两者都没有时只抽帧、跳过识别。同时给了
`--ocr-json` 时以它为准。每帧的识别结果缓存在 `ocr_cache/`，重跑不会重复调用。

GUI 可手动指定托管、本机或只抽帧。CLI 可用环境变量 `MAIJEV_OCR_ENGINE=api|local|frames|auto`，默认 auto。托管模式上传代表帧，本机模式不会自动切换到托管。模型下载到 `~/.paddlex/official_models/`，可用 `PADDLE_PDX_CACHE_HOME` 更改缓存根目录。默认下载源 BOS，可通过 `PADDLE_PDX_MODEL_SOURCE` 覆盖。下载期间请保持 GUI 服务运行，浏览器可以刷新。下载失败后可以重试。

### 稀疏代表帧抽取

使用 `--extract-frames` 按 grillmaster 验证过的策略抽取少量代表帧：

- 跳过开头约 3 秒，避开电视台片头/台标；
- 每 120 秒抽一帧；
- 末尾预留 1.5 秒安全距离，避免快定位落在最后 GOP；
- 等比缩放到最长边 768px；
- 帧文件和 manifest 缓存到 `work_dir/reference_frames/`。

```bash
uv run python -m flows.maijev.pipeline \
  input.mp4 \
  runs/example \
  --extract-frames \
  --translate
```

输出：

```text
runs/example/reference_frames/
├── frames/                    # JPEG 帧文件
└── frames_manifest.json       # 帧时间戳和路径清单
```

也可以把这些代表帧交给你自己的 OCR 工具，再把结果通过 `--ocr-json` 传回——有
Jev 凭据（TypeSafe 或 Cloudflare）会先经 Jev 分类筛选，没有则原文直进 pre-pass。

输入支持以下三种 JSON 形状：

```json
[
  {
    "track_id": "ocr-001",
    "text": "武元唯衣",
    "first_seen": 12.3,
    "last_seen": 14.8,
    "ocr_score": 0.98
  }
]
```

也支持 `{"items": [...]}` 或 `{"ocr_tracks": [...]}`。每个 observation 至少需要
`item_id`、`track_id` 或 `id` 之一，以及非空的 `text`；时间、OCR 分数和 `bbox`
为可选字段。

```bash
# 可选：此处示例使用 Cloudflare；也可配置 TypeSafe，见 configuration.md
export CLOUDFLARE_ACCOUNT_ID=...
export CLOUDFLARE_API_TOKEN=...

uv run python -m flows.maijev.pipeline \
  input.mp4 \
  runs/example \
  --ocr-json ocr_observations.json \
  --translate
```

该阶段输出：

```text
runs/example/jev_cache/               # Jev 分类响应缓存
runs/example/ocr_classification.json  # 每个 OCR observation 的分类
runs/example/ocr_context.txt          # Jev 筛选结果（调试观察用）
runs/example/prepass_cache/           # pre-pass 响应缓存
runs/example/glossary.md              # pre-pass 产出的自动词库
```

pre-pass 在翻译阶段运行：`--ocr-json`、`--prepass` 或来源 cast 信息任一存在时触发。
都没有时不新建自动词库，但会复用工作目录中已有的 `glossary.md`。


## 指定基线 SRT 路径

`--srt` 只控制确定性基线 `out.srt` 的路径；LLM 输出仍写入工作目录。

```bash
uv run python -m flows.maijev.pipeline \
  input.mp4 \
  runs/example \
  --srt outputs/example_base.srt \
  --translate
```

输入可以是视频或音频，实际音频格式由 ffmpeg 读取。建议每个输入文件使用独立的
工作目录。

## 外部术语表

开源版本不内置任何词库。如果某个项目需要固定人名、作品名或专有名词译法，可以
在仓库外准备一个普通文本文件：

```text
原文术语 -> 固定译法
另一个术语 -> 另一个译法
```

运行前设置：

```bash
export TRANSLATE_GLOSSARY_PATH=/path/to/private-glossary.md
```

一行也可以写同一实体的多种写法：`原文 / 变体 -> 固定译法`。程序把自动词库、
基础词库和人工词库按实体合并成一张表再注入 prompt：人工条目命中自动词库的某个
实体（原文、变体或译名相同）时，直接改写那个实体的译名，模型不会同时看到两个
答案。翻译完成后，人工条目里含假名的原文如果还留在中文里，程序会替换成固定译法。
不设置该变量时，仍会使用工作目录中已有的自动词库。
词库内容会发送给所配置的翻译模型；文件由使用者自行维护，不应提交私人词库。

## 中日双语：听音频校正日文

只看文字的 pre-pass 能发现可疑写法，却无法确认原话，翻译模型也只能按上下文猜；
所以中文可能是对的，双语里的日文却仍是听错的写法。勾选「中日双语」（CLI `--bilingual`）
后，在 pre-pass 之后、翻译之前多一步：

```text
合并后的日文行 + 音频片段（按字幕行边界切，默认每段 10 分钟，Ogg/Opus 32 kbps）
  + 本片资料（自动词库和人工词库的日文写法，不含中文译名）
  + 重点确认（pre-pass review 里的可疑写法，不含它的猜测理由）
  → Gemini 听音频，只返回需要改的行 {"edits": [{"id", "ja", "reason"}]}
  → 程序按 id 改文字，不增删行、不动时间
  → out_llm_ja.srt 改写为校正后的日文 → 翻译 → out_zh.srt / out_ja_zh.srt
```

- 每处修改写进 `ja_corrections.json`（时间、原文、改后、理由），可以逐条对照音频核对；
  改后比原文长一倍以上的会被拒绝（记为 `applied: false`），因为那是在补句子而不是改错。
- 某一段请求失败时，其余段照常校正，日文和中文字幕照常输出，但**不输出中日双语**，
  任务以错误结束；重新运行时成功的段从 `correct_cache/` 读取，只重试失败的段。
- 费用：Gemini 按约 32 token/秒计音频，1 小时约 11.5 万输入 token，加上字幕文字。
- 只支持 Gemini 原生接口；`CORRECT_MODEL` 可单独指定模型，见 [配置](configuration.md)。

## Web GUI（可选）

<a id="web-gui可选"></a>

不想敲命令行、或者视频放在另一台机器上，可以起一个本地 Web 界面：

```bash
uv sync --extra gui
uv run python -m flows.maijev.gui            # http://127.0.0.1:8792
uv run python -m flows.maijev.gui --host 0.0.0.0 --runs /vol1/maijev_runs   # 放服务器上
```

GUI 是 CLI 的薄壳：每个任务就是一个 `python -m flows.maijev.pipeline` 子进程
加一个 work_dir，进度、结果、词库全部从 work_dir 里已有的文件推导，pipeline
本身零改动。功能：

- 选本地文件（可浏览服务器目录）或粘贴 BV / TVer / Abema / YouTube 来源。
- 七阶段进度（音频 → ASR n/m → 合并 → 词库 → 校正 → 翻译 → 完成）+ 实时日志；没勾中日双语时跳过「校正」。
- 下载 `out_ja_zh.srt`（中日双语，勾选时）/ `out_zh.srt` / `out_llm_ja.srt` / `out.srt` / `ja_corrections.json`（日文校正记录）；有双语文件时优先预览它。
- 左上角显示版本号（括号里是 git 提交号），点开是 [CHANGELOG.md](../CHANGELOG.md) 的更新内容。
- **共享人工词库**：新建任务表单里选择词库，或填「词库名」后保存、删除 `glossaries/<名字>.md`（已在
  `.gitignore`），开始前保存好，第一遍翻译就会用上；点「开始」时未保存的修改会先自动保存。
- **本任务人工词库**：右侧编辑 `glossary_user.md`（`原文 -> 写法`），「保存并重翻」
  在输入、模型和前序配置未变时复用 ASR / 合并缓存；人工词库也是 pre-pass 的输入，词库变化会让
  pre-pass 和翻译重新运行。
- **人工词库分层**：`.env` 的 `TRANSLATE_GLOSSARY_PATH` < 共享词库 < 本任务词库，按原文
  去重、后者覆盖前者，合并结果写入 `glossary_effective.md` 并作为 `TRANSLATE_GLOSSARY_PATH`
  交给翻译；只有一层时直接使用该文件。三层整体优先于自动词库。

凭据状态在顶栏显示（只显示有无，不显示值）。绑定 `127.0.0.1` 时无鉴权；
要对外暴露请自己套一层反向代理或 SSH 隧道，服务本身没有账号体系。

## 故障排查

### `OPENROUTER_API_KEY not set`

```bash
export OPENROUTER_API_KEY=sk-or-v1-...
```

### LLM 请求失败或超时

检查 Gemini key、模型名称、网络连接和 `LLM_MAX_OUTPUT_TOKENS`，修正后使用同一
工作目录重跑，优先复用已成功的缓存。仅在确认缓存损坏或需要强制重跑时清理对应缓存。

### ASR chunk 遇到 429

代码会自动退避重试。不要同时启动多个相同长视频任务；重新运行时会复用已经成功
的 chunk 缓存。

### 修改 prompt 后结果没有变化

缓存键已包含 system prompt 和 model，prompt/模型/词库变更会自动失效。如果
仍想强制重跑：

```bash
rm -rf runs/example/merge_cache
rm -rf runs/example/zh_cache
rm -rf runs/example/prepass_cache
```

### 日文和中文字幕行数不一致

```bash
grep -cE '^[0-9]+$' runs/example/out_llm_ja.srt
grep -cE '^[0-9]+$' runs/example/out_zh.srt
cat runs/example/timings.json
```

翻译阶段会对空译文回退到原文。renderer 仍会跳过只含标点、没有可显示文字的块。
整行只有语气词、被模型整行省略的 cue 不会出现在 `out_zh.srt`（双语文件里只显示日文），
所以中文条数比日文少是正常的。

### 双击启动后提示「自动更新跳过」

`start.bat` / `start.command` 只做 `git pull --ff-only`，本地改过仓库里的文件（例如
`flows/maijev/translate_prompt.md`）就不会更新。先备份自己的改动，再恢复到远端版本：

```bash
git diff > my_changes.diff
git fetch origin
git reset --hard origin/master
```

`.env`、`runs/`、`glossaries/` 不在仓库里，不受影响。个人词库放 `glossaries/` 或用
`TRANSLATE_GLOSSARY_PATH` 指向，不要直接改仓库文件。
