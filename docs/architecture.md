# 流水线实现与缓存

[返回 README](../README.md)

## 工作目录和缓存

完整运行后的目录结构：

```text
work_dir/
├── audio.wav                 # 16kHz、单声道、PCM 音频
├── chunks/
│   ├── manifest.json         # chunk 起止时间和文件列表
│   ├── chunk_00.wav          # 静音点对齐的约 5 分钟音频
│   ├── chunk_00.wav.json     # MAI ASR 原始响应缓存
│   └── ...
├── asr.json                  # 合并后的统一 ASR payload
├── out.srt                   # 确定性基线 SRT
├── download/                 # 远程来源下载的视频（B 站播放器接口 / yt-dlp）
├── source_meta.json          # 来源平台 / ID / URL / cast 名单（远程来源时）
├── reference_frames/         # 稀疏代表帧 + manifest（--extract-frames，可选）
├── ocr.json / ocr_cache/     # 按引擎和代表帧缓存的识别结果
├── jev_cache/                # Jev OCR 分类的 per-batch JSON 缓存（可选）
├── ocr_classification.json   # Jev 分类结果（可选）
├── ocr_context.txt           # Jev 筛选结果（调试观察用，可选）
├── prepass_cache/            # pre-pass 响应缓存（可选）
├── glossary.md               # pre-pass 产出的自动词库（可选）
├── merge_cache/              # merge LLM 的 per-batch JSON 缓存
├── out_llm_ja.srt            # LLM 合并后的日文 SRT（--bilingual 时为校正后的日文）
├── correct_cache/            # 日文校正的音频片段（.ogg）与 per-segment 响应缓存（--bilingual）
├── ja_corrections.json       # 日文校正记录：模型、失败段、每处修改（--bilingual）
├── zh_cache/                 # translation LLM 的 per-batch JSON 缓存
├── out_zh.srt                # 中文字幕
├── out_ja_zh.srt             # 日文在上、中文在下的双语字幕（--bilingual）
└── timings.json              # 阶段耗时
```

缓存原则：

- `chunks/*.wav.json` 存在时，不重复调用对应的 ASR 请求。
- `merge_cache/` 按 atom 内容 + system prompt + model hash 缓存合并结果。
- `zh_cache/` 按字幕行内容 + system prompt（含合并后的术语表）+ model hash 缓存
  翻译结果。
- `prepass_cache/` 按 OCR anchor + 日文行 + system prompt + model hash 缓存。
- `correct_cache/` 按音频片段 + 日文行 + 本片资料 + system prompt + model hash 缓存；
  失败的段不缓存。
- prompt、模型或词库变更都会使对应缓存自动失效，无需手动删除。
- 已完成的 ASR chunk 不需要删除。

修改人工词库后，翻译缓存自动失效，使用原命令重跑即可。仅需强制重新翻译时：

```bash
rm -rf runs/example/zh_cache
uv run python -m flows.maijev.pipeline \
  input.mp4 \
  runs/example \
  --translate
```

## 流水线阶段

### 1. 音频抽取和切片

`chunker.py` 使用 ffmpeg 抽取 16kHz 单声道 PCM，再使用 `silencedetect` 找静音点，
把长音频切成约 5 分钟的 chunk。切点优先落在目标时间附近的静音区，并记录每个
chunk 相对于完整音频的起始偏移。

### 2. MAI-Transcribe-2 ASR

`transcriber.py` 调用：

```text
POST https://openrouter.ai/api/v1/audio/transcriptions
model: microsoft/mai-transcribe-2
```

请求包括：

- `response_format=verbose_json`
- `timestamp_granularities=["word"]`
- speaker diarization
- 可选 phrase list biasing
- `transcribeStyle=verbatim`

默认 phrase list 为空，不包含任何领域名称。需要专有名词 biasing 时，可以在调用
`build_payload()` 或 `transcribe_chunk()` 时传入自己的 `phrases` 列表。

ASR 对 429、500、502、503、504 等临时错误自动退避重试，成功响应写入 chunk
旁边的 JSON 缓存。

### 可选：Jev OCR 分类与纯文本 pre-pass

`--ocr-json` 阶段只读取外部 OCR observation，并把每个 observation 放进 Jev
`state.items`，通过 `choice` 问题分类为人名、节目名、地点/品牌、普通对白、效果
文字、噪声或未知。分类响应按完整请求体 hash 缓存到 `jev_cache/`。Jev 后端
二选一：官方 TypeSafe API（`TYPESAFE_API_KEY`）或 Cloudflare Workers AI
（`CLOUDFLARE_ACCOUNT_ID` + `CLOUDFLARE_API_TOKEN`）。

随后 `prepass.run_prepass()` 把 anchor 与 merge 产出的全部日文行一起发给
Gemini 做**一次共享的纯文本调用**，产出一句话主题和 `glossary.md` 自动词库
（每个实体一行 `[类别] 原文 / 变体 -> 译名`，与 `TRANSLATE_GLOSSARY_PATH` 同语法；
人工词库作为静态词库一并传入）。翻译前 `glossary.py` 把自动、基础、人工三层按实体
合并成一张表（人工优先），翻译后强制替换人工条目中残留的假名原文。anchor 来源可以是：

- Jev 筛出的 OCR 实体（有凭据时）；
- 未筛选的 OCR 原文（无 Jev 凭据时）；
- 远程来源的 cast 名单（TVer/Abema，权威人名，绕过 Jev 直进）。

这个词库——而不是原始 OCR 文字——注入每个翻译批次，以减少全片译名漂移，仍需人工校对。

字幕合并阶段不接收 OCR 内容。没有 `--ocr-json`、没有 cast 数据也没有
`--prepass` 时，Jev 和 pre-pass 都不会被调用。


### 3. Atom 拆分

`segment_llm.build_atoms()` 按 word-level 时间戳切分 atom：

- speaker 切换
- 词间静音至少 1 秒
- 硬标点：`。！？?!`
- 软标点：`、，,：:；;`
- 单个 atom 超过 48 字时的长度兜底

基础边界来自时间戳，LLM 不参与这一阶段。

#### 短促相槌预处理

普通 `うん` 和重复形式在进入 merge LLM 前确定性处理：

- 同 speaker 且相邻间隙不超过 2 秒：并入邻句。
- 跨 speaker 且没有同 speaker 邻句：并入时间间隙更小的邻句，并保留 ` -`
  speaker 分隔符。
- 不同 speaker 的近距离 `うん / うん` 保留为独立 atom，以显示对话轮换。
- 超过 2 秒的长停顿不强行合并。

这不是领域词库，而是字幕结构处理，用于避免纯相槌在翻译后变成空字幕。

### 4. LLM 合并

`segment_llm.merge_utterances()` 按 batch 发送 atom。当前配置：

```text
BATCH_SIZE = 1000 atoms   （SEGMENT_BATCH_SIZE 可调）
MAX_WORKERS = 2
CONTEXT_TAIL = 20 atoms
```

LLM 输入格式：

```text
id | speaker | gap | text
```

LLM 返回**完整分区**：每个 atom 恰好出现一次，独立成条的 atom 也单独成组。

```json
{"segments": [[0, 1], [2], [3, 4]]}
```

程序收到 segments 后会：

1. 校验所有组按顺序展开后正好是该 batch 的 `start..end-1`；遗漏、重复、乱序或
   空组都视为无效，重试一次，仍无效则 batch 失败。
2. 单 atom 的组不进入缓存，缓存里只有模型返回的多 atom 合并组。
3. 读取缓存后，在跨越过长静音（≥ 停顿上限，默认 `MAX_MERGE_GAP_S` = 2.0，`SEGMENT_MAX_GAP_S` / `--max-gap` 可调）处拆开 segment，而不是整组丢弃；改上限不需要重新调用模型。
4. 根据组内首尾 atom 恢复 `start` 和 `end`。

LLM 不接收也不生成最终 SRT 时间戳。如果 merge batch 连续失败，程序直接报错，
不会把失败 batch 静默伪装成成功结果。

### 可选：中日双语的日文校正（`--bilingual`）

pre-pass 之后、翻译之前，`correct.py` 按字幕行边界把音频切成不超过
`CORRECT_SEGMENT_SECONDS`（默认 600）的片段，每段一次 Gemini 请求：音频以
`inlineData`（`audio/ogg`）随请求发送，文字部分是本片资料、重点确认和
`id<TAB>相对时间<TAB>日文`。模型只返回要改的行，程序按 id 替换文字，行数和时间不变。
校正后的日文写回 `out_llm_ja.srt`，再进入翻译；`trim_heads` 在改动过的行首匹配不上
逐字时间时保持原时间。设计取舍见 [HISTORY.md](../HISTORY.md) §9，用法见
[进阶使用](usage.md#中日双语听音频校正日文)。

### 5. 中文翻译

翻译阶段接收已经合并后的日文字幕行：

```text
id<TAB>日文字幕文本
```

翻译 LLM 返回：

```json
{
  "lines": [
    {"id": 0, "zh": "我平时不是都把提问回答", "skip_head": "なんか、あのー、"},
    {"id": 1, "zh": "下一行译文"}
  ]
}
```

`skip_head` 可选：模型省略了日文开头的语气词时写出被省略的原文；整行都是语气词时
`zh` 为空。是否省略由模型按 prompt 判断。

程序按 `id` 对回 `MergedLine`：

```text
MergedLine + translated zh + 核对后的 skip_head
  → trim_heads()：用 MAI 逐字时间把中文 cue 的开始挪到省略部分之后（提前 0.1s，剩余不足 0.5s 不挪）
  → render_srt()
  → out_zh.srt / out_ja_zh.srt（out_ja_zh.srt 仅 --bilingual；out_llm_ja.srt 保持原时间）
```

程序只信任 `skip_head` 开头由语气词组成、并在标点处结束的部分（`_filler_head`），
所以「でも」「本当に」等有意义的词、以及「はいつも」「こういう」这类形近写法不会被挪掉。
整行省略只在整行都是语气词时生效：中文 SRT 不出该 cue，双语 SRT 只保留日文；
其他空译文仍回退为日文原文。

翻译 LLM 不负责输出时间轴；时间轴来自 ASR word 时间戳和程序的 atom/group 边界。

翻译配置：

```text
BATCH_SIZE = 1000 lines   （TRANSLATE_BATCH_SIZE 可调）
MAX_WORKERS = 2
maxOutputTokens = 65536
```

确定性后处理包括：

- 校验每个输入 id 是否都有返回。
- 清理多余标点和格式。
- 保留 ` -` speaker 分隔符。
- 空译文回退到对应原文，避免静默丢行。

## 当前限制

- speaker 编号只保证在单个 ASR 请求范围内有效；跨 chunk 不保证同一个人继续使用
  同一个编号。严格的全片 speaker identity 需要额外的全局 diarization 或 speaker
  embedding。
- LLM 的响应速度和最大输出长度取决于具体模型和后端；`65536` 是配置上限，不
  代表每次调用一定生成这么多 token。
- phrase list 需要调用方按领域自行传入，不由仓库维护。

## 目录结构

```text
maijev/
├── flows/maijev/
│   ├── chunker.py              # 音频抽取、静音切片
│   ├── transcriber.py          # OpenRouter MAI ASR
│   ├── merge.py                # chunk 偏移合并
│   ├── segment_llm.py          # atomize + merge LLM
│   ├── segment_prompt.md       # 通用日文断句 prompt
│   ├── translate_llm.py        # 翻译 LLM + SRT renderer
│   ├── translate_prompt.md     # 通用日译中翻译 prompt
│   ├── prepass.py              # 纯文本 pre-pass → glossary.md
│   ├── prepass_prompt.md       # pre-pass 词库生成 prompt
│   ├── correct.py              # 中日双语：Gemini 听音频校正日文
│   ├── correct_prompt.md       # 日文校正 prompt
│   ├── version.py              # 版本号（pyproject + git 提交号）与 CHANGELOG 解析
│   ├── frames.py               # 稀疏代表帧抽取（OCR/JEV 用）
│   ├── ocr.py                  # 本机 / 托管 PaddleOCR → observation JSON
│   ├── jev.py                  # TypeSafe / Cloudflare Jev OCR 分类
│   ├── llm.py                  # Vertex / AI Studio / OpenRouter client
│   ├── source.py               # 远程来源下载（B 站播放器接口 / yt-dlp）+ TVer/Abema cast
│   ├── pipeline.py             # CLI 编排入口
│   ├── seg_lab.py              # 断句实验台
│   └── gui/                    # 可选 Web GUI（FastAPI + 单页）
│       ├── server.py           #   子进程 + SSE + work_dir 文件暴露
│       └── static/             #   index.html / app.js
├── docs/                       # 使用指南与实现说明
├── services/
├── tests/                      # 纯函数测试（不调 LLM/ffmpeg）
├── pyproject.toml
└── README.md
```
