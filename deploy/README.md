# Docling Serve — V100 部署栈

模型推理统一交给 LocalAI，docling 容器本身只保留 standard 流水线需要的专用模型。

## 两条流水线

| 流水线 | 用途 | 实测（V100，NVIDIA SLA p1） |
| --- | --- | --- |
| `standard`（默认） | 原生 PDF：直读字符流，金额/编号零幻觉 | 4–6 秒/页，5267 字 |
| `vlm`（按需） | 扫描件、无线合并表、密集公式 | 58–60 秒/页，5271 字 |

### 中文实测（《环球科学》2025-05，98 页）

| 场景 | standard | vlm(MinerU) |
| --- | ---: | ---: |
| 中文文本层 p30-31 | **22.3 s / 2 页** | 112 s / 2 页 |
| 中文文本层 p40-41 | **22.3 s / 2 页** | 112 s / 2 页 |
| 扫描件（纯图片，1 页） | **12.0 s** | 58 s |

排版质量（p40-41，同一页）：

| 指标 | standard | MinerU |
| --- | ---: | ---: |
| 中文字符间多余空格 | 80 | **6** |
| 半角引号（应为全角） | 18 | **0** |
| 连字符代替破折号 | 5 | **0** |
| 正常破折号 `——` | 0 | **5** |
| 纯中文字数 | 2352 | 2372 |

扫描件那页 MinerU 还补回了 standard 漏掉的页眉（`精神病学 PSYCHIATRY`），
人名括号也用对了全角（`查伦·森克尔（Charlene Sunkel）`）。

**结论**：中文材料上 MinerU 的排版规范化明显更好（空格、引号、破折号都对），
代价是约 5 倍耗时。英文原生 PDF 上 standard 已经够用且快 9 倍。
所以默认保持 standard（不需要预设名、开箱即用），中文材料按需显式走 vlm。

standard 内部：版面 heron(RT-DETR) + 表格 TableFormer(accurate) + OCR RapidOCR + 公式 CodeFormulaV2。
vlm 内部：整页图发给 LocalAI 上的 MinerU 2.5 Pro（vLLM），docling 不加载权重。

## 调用方式

```bash
# standard（默认，不传 pipeline 即可）
curl -X POST http://host:5001/v1/convert/file -F "files=@a.pdf"

# vlm —— 必须显式带预设名
curl -X POST http://host:5001/v1/convert/file \
  -F "files=@a.pdf" -F "pipeline=vlm" -F "vlm_pipeline_preset=localai-mineru"
```

> ⚠ docling-serve 1.41 在只传 `pipeline=vlm` 时**不会**套用服务端默认预设，
> 而是回退到内置的 granite-docling 本地权重（会下载并在容器内推理）。
> 必须显式传 `vlm_pipeline_preset`。

多页或大文档请走异步接口 `/v1/convert/file/async` + `/v1/status/poll/{task_id}`，
同步接口单页约 60 秒，容易撞超时。

## 为什么 VLM 选 MinerU 而不是 granite-docling

1. granite-docling-258M 官方标注中文为 experimental
2. 它在不支持 BF16 的卡上必须 fp32，V100 上要 56 秒/页
3. MinerU 2.5 Pro 中文/表格/公式强，vLLM 0.19.1 原生支持

## 镜像

`ghcr.io/xyonium/docling-serve-v100:latest` = 上游 docling-serve 1.41 + torch 2.14.1+cu126。

- 上游只保留 cu132 依赖组（CUDA 13.2），而 PyTorch cu130+ 不含 sm_70，V100 跑不了
- cu126 分支按官方公告支持 Volta 到 2.14（2.15 起不再发 CUDA 12.6 轮子）
- 构建期断言 `sm_70` 在编译目标里，缺了直接失败

## 升级注意

`deploy/docling.env` 里的预设 JSON 会随 docling 版本变 schema（1.30 的 `api_overrides`
在 1.41 已改成 `engine_options`）。CI 会用镜像自身的 pydantic 模型校验这些预设，
schema 不兼容时构建直接失败。

## 表格模型：为什么默认用 tableformer_v1_accurate 而不是 v2

用一份 4 页的中文经营报告实测（含常规横线表、三线表、多级合并表头、跨页长表）：

| | grid 尺寸 | 单元格 | 空格 | 耗时 |
| --- | --- | --- | --- | --- |
| `tableformer_v1_accurate` | 7x5 / 21x5 / 11x6 | 35 / 105 / 66 | **0 / 0 / 0** | **4.03 s** |
| `tableformer_v2` | 7x8 / 23x10 / 11x10 | 56 / 230 / 110 | 27 / **156** / 36 | 8.03 s |

同一张 6 列表格的渲染结果：

```
v1:  | 营业收入 | 128,460 | 114,280 | 14,180 | 12.41% 交付订单增加 |
v2:  | 营业收入 |         |         |        |         |          | 交付订单增加
```

v2 把 6 列切成 8 列，数值散落到错误单元格，还出现重复（9,860 出现两次），
230 个格子里 156 个为空。官方模型卡也标注 TableFormerV2 是 **Preview**，
并说明 Docling 默认仍是 V1。

**结论：保持 `tableformer_v1_accurate`，不要切 v2。**
（`tableformer_v2` 的权重不在默认 artifacts 里，需要
`docling-tools models download tableformerv2` 单独下载 201 MB。）

## 功能验证清单（2026-12-06 实测）

### 已验证可用

| 功能 | 结果 | 备注 |
| --- | --- | --- |
| 输入 PDF / DOCX / XLSX / PPTX / HTML / MD / PNG | ✅ | 7 种全部成功，表格都能提取 |
| standard 流水线 | ✅ | 6 秒/页 |
| vlm 流水线（MinerU） | ✅ | 57 秒/页 |
| OCR | ✅ | 扫描件 5/5 字段正确（跑在 CPU） |
| 表格结构 | ✅ | v1_accurate 优于 v2 |
| 图片描述 | ✅ | standard 下正常 |
| 图表提取 | ✅ | CSV 数值全对 |
| **公式增强** | ✅ | arXiv 论文 15 页提取出 6 条 LaTeX |
| **代码增强** | ✅ | 代码块识别为 code，换行缩进保留 |
| chunking | ✅ | hierarchical |
| 异步接口 | ✅ | `/v1/convert/file/async` + 轮询 |
| 批量转换 | ✅ | 多文件返回 `converted_docs.zip` |

### 已知问题

**① 公式 LaTeX：本地模型不可用，已改走 LocalAI MinerU**

同一批公式（arXiv 1706.03762 第 1-8 页）三种后端对比：

| 后端 | 输出 | 耗时 |
| --- | --- | ---: |
| 本地 `codeformulav2` | `A t t e n t i o n ( Q , K , V ) = \text {softmax} ( ... ) V & & ( 1 )` | 20.1 s |
| LocalAI `granite-vision-4.1-4b` | `A t t e n t i o n ... \tag { 1 }` | 16.1 s |
| **LocalAI `MinerU2.5-Pro`** + `expansion_factor=0.08` | `\operatorname{Attention}(Q, K, V) = \operatorname{softmax} \left(\frac{QK^T}{\sqrt{d_k}}\right) V \tag{1}` | 26.0 s |

**MinerU 是唯一没有单字符拆分的**，公式编号也是正确的 `\tag{1}`。
已把 `DOCLING_SERVE_DEFAULT_CODE_FORMULA_PRESET` 指向自定义预设 `localai_formula`（engine_type=api）。

### 单字符拆分的根因（已查实）

**训练数据格式**，不是精度或参数问题。`codeformulav2` 和 `granite_docling`
都在 `docling-project/SynthFormulaNet` 上训练，该数据集卡明确写着：

> Each formula has been normalized so that each LaTeX symbol is separated by a space.

官方 [issue #2374](https://github.com/docling-project/docling/issues/2374)
用同一篇《Attention Is All You Need》复现了几乎一样的输出；
[PR #2383](https://github.com/docling-project/docling/pull/2383) 维护者确认
"the training data was intentionally standardized in that way"，该 PR
提的 regex 清理**未合并且已关闭**。

配套的源码事实（docling v2.155.0）：
- `CodeFormulaVlmModel._get_prompt()` 硬编码发 `<formula>`/`<code>`，
  **忽略 `model_spec.prompt`**——所以给 API 预设写 prompt 实际不生效
- `max_new_tokens` 固定 2048（预设里的 4096/8192 不起作用）
- `options.scale` 被忽略，实际固定 `images_scale=1.67`（=120 DPI，对齐训练分辨率）
- `expansion_factor` 是唯一有效可调的裁剪参数，官方 enrichments 文档
  推荐 `0.08` 用于降噪
- CodeFormulaV2 没有官方量化版，631 MB 就是 BF16 checkpoint 本身

### VLM 流水线也能出好公式，但慢 17 倍

`pipeline=vlm` + `localai-mineru` 走 MinerU 原生两阶段（第二阶段就是
`"\nFormula Recognition:"`），第 1-8 页结果：

```
\[\text {Attention} (Q, K, V) = \text {softmax} (\frac {Q K ^ {T}}{\sqrt {d _ {k}}}) V \tag {1}\]
```

质量相当，但 **382 秒 / 8 页（48 秒/页）**，而 standard + 公式增强只要 26 秒。
所以数学文档密集时，仍推荐 standard 管线 + 本预设。


```
$$A t t e n t i o n ( Q , K , V ) = \text {softmax} ( \frac { Q K ^ { T } } { \sqrt { d _ { k } } } ) V$$
```

**已把预设改成 fp32 复测，输出与 bf16 完全一致**，所以不是 V100 无 BF16 导致的模拟推理问题。

真实原因：模型对斜体数学字形的 OCR 行为。同一篇论文里
`Concat` / `FFN` / `softmax` / `cos` 都完整，只有 `Attention` / `head`
被拆成单字符。属于模型特性，需要下游做正则合并。

尽管如此，仍保留 `codeformula_fp32` 预设：V100 是 sm_70，没有 BF16 硬件，
跑 bf16 会走 PyTorch 的模拟路径，fp32 至少是确定性的正确路径。

**② 图片导出：需要显式设 `image_export_mode`**

默认 `placeholder` 只输出 `<!-- image -->`。实测（含图文档，单页）：

| 模式 | md 字符 | 效果 |
| --- | ---: | --- |
| `placeholder`（默认） | 1609 | `<!-- image -->` |
| `embedded` | 47321 | base64 内嵌，2 张图 |
| `referenced` | 1763 | `![](引用)`，2 张图 |

要插图就传 `image_export_mode=embedded`（体积会大幅增加）或 `referenced`。

**③ VLM 流水线下图片描述为空**

standard 下正常；VLM 模式下描述 0 字。VLM 本身已把整页当图读，描述属于额外增强，
暂不视为阻塞问题。

**④ 内嵌为图片的公式不会被识别为 formula**

用 matplotlib 渲染成 PNG 再嵌入 PDF 的公式，版面模型判为 `picture`，
CodeFormulaV2 不会处理。只有矢量排版的公式才会触发。

### 音频

docling 自带的 whisper 模型未安装。实测走 **qwen-asr → VTT → docling** 可行：

```
60 秒会议音频 → LocalAI qwen3-asr-batched（12.2 秒，256 字）→ VTT → docling 输出分段正文
```

### 多 worker

`DOCLING_SERVE_ENG_LOC_NUM_WORKERS=2` 可正常启动和转换，但实测无性能收益：
并发 2 篇 8 页论文，1 worker 和 2 worker 都是 10 秒。瓶颈在单页处理，不在并发度。

### 公式增强的 `\[ ... \]` 包裹问题已修复（在后端解决）

**现象**：走 API 调 MinerU 时，模型给公式自带一层 `\[ ... \]`，
docling 的 `_post_process()` 不剥离，于是 Markdown 变成嵌套
`$$\[...\]$$`，HTML/MathML 里 `\[` 变成字面 `<mi>` 元素（8 页文档 12 处）。

**这不是自定义后端不匹配**：
- `vllm-mineru/backend.py` 只是 vLLM 的 gRPC 封装，patch 全在采样层
  （logits processor、skip_special_tokens），从不改文本
- docling 官方 MinerU 适配器 `mineru_utils.py` 也是原样收下
  （`text = (region.content or "").strip()`）
- 所以 `\[ ... \]` 是模型自己的输出约定，官方路线同样存在

**修复位置：后端 `backend.py`，带条件**

只对 docling 富化路径生效——判据是 prompt 里含 `<formula>` / `<code>`：

```python
if content and _ENRICH_TAG_RE.search(prompt or ""):
    content = _strip_enrichment_wrappers(content)   # 剥外层 \[ ... \] 或 ``` 围栏
```

MinerU 自己的路线发的是 `"\nLayout Detection:"` / `"\nFormula Recognition:"` /
`"\nText Recognition:"`，不含这两个标签，因此**完全不受影响**
（已实测 VLM 管线 2 页正常输出 3164 字）。

修复后实测：MD 与 HTML 里 `\[` 均为 0 处，公式为
`$$\operatorname{Attention}(...) \tag{1}$$`。

备份在 `/backends/vllm-mineru/backend.py.bak-<时间戳>`。
这是本地修改，**LocalAI 镜像升级后需要重新应用**。

### 仍存在的缺陷：裸 `<formula>` 让模型越界

有一条公式输出 `\mathrm{wherehead_{i}=Attention(...)}` ——
把正文的 "where" 和下一行的 `head_i = ...` 粘成了一个 `\mathrm{}`。

根因是 docling 的 `_get_prompt()` 硬编码发 `<formula>`，而这是
CodeFormulaV2/Granite-Docling 的控制 token，不是 MinerU 的指令格式。
模型把它当整页解析任务，于是把相邻行一起读了进来。

这属于模型看图行为，后端改不了，只能换 VLM 管线或接受。

## Chunking 的正确用法（实测，2026-12-07）

### 决定切分器的是 URL 路径，不是 `DEFAULT_CHUNKING_PRESET`

服务端默认保持 `hierarchical` 即可。同一个生产实例（默认 hierarchical）实测：

| 端点 | chunks | num_tokens |
| --- | ---: | --- |
| `POST /v1/chunk/hybrid/file` | **12** | 22 / 16 / 15 / 17 … |
| `POST /v1/chunk/hierarchical/file` | 4 | 全 `None` |

`:5001` 两次都传了相同的 `chunking_tokenizer` + `chunking_max_tokens`，只有路径不同。
所以 `/v1/chunk/*` 用的是**请求里的扁平 `chunking_*` 字段** + 路径对应的切分器，
`DEFAULT_CHUNKING_PRESET` 对这两个端点不起作用。

### 要 token 约束的块，必须显式传 `chunking_max_tokens`

`Qwen3-Embedding-0.6B` 的 `model_max_length` 是 32768；不传 `chunking_max_tokens` 时
HybridChunker 读到 32768，几乎不会切分（实测整份合同仍是 1 块）。

推荐请求：

```bash
curl -X POST http://127.0.0.1:5001/v1/chunk/hybrid/file \
  -F "files=@doc.pdf" \
  -F "chunking_tokenizer=Qwen/Qwen3-Embedding-0.6B" \
  -F "chunking_max_tokens=512"
```

`chunking_tokenizer` 与下游 embedding 模型对齐即可；内置预设里
`granite_embedding_278m` / `multilingual_e5_large` 都是 XLM-R 体系（原生中文），
`minilm_l6` 是英文 WordPiece 词表，**中文会被切碎，不要用**。

### 自定义 chunking 预设不可用（上游 bug）

`DOCLING_SERVE_CUSTOM_CHUNKING_PRESETS` 里的预设无法作为默认值使用，会 `KeyError`。
根因在 `docling_jobkit/convert/manager.py` 的 `_build_preset_registries()`：
Chunking Registry 把 `"default"` 硬编码成 `source="docling"`，漏了其它 registry 都有的一行
「默认值在自定义预设里则标记为 custom」的判断，于是 `parse_chunking_options()` 去
`CHUNKING_PRESETS` 里找不到就抛错。所以**不要设自定义 chunking 预设**，
用上面的请求级参数即可。

### `HF_HOME` 必须在卷里

tokenizer 默认下载到 `$HOME/.cache/huggingface`，而容器里 `HOME=/tmp`，
重建容器就丢、下次要重新下载。compose 已把 `HF_HOME` 指到
`/opt/app-root/src/.cache/huggingface`（在 `docling_cache` 卷内）。

## 输入格式实测（2026-12-07）

docling 声明支持 37 种格式 / 95 个扩展名。实测了其中 19 种：

| 格式 | 结果 | 备注 |
| --- | --- | --- |
| PDF / DOCX / XLSX / PPTX | ✅ | |
| ODT / ODS / ODP | ✅ | LibreOffice 系 |
| EPUB | ✅ | |
| HTML / MHTML | ✅ | |
| Markdown / LaTeX(.tex) | ✅ | |
| Email(.eml) / iCalendar(.ics) | ✅ | |
| VTT | ✅ | 配合 ASR 用 |
| 图片 jpg / tiff / webp / png | ✅ | |
| **RTF** | ❌ | 报 “unexpected error while opening”，镜像里缺可选依赖；官方声明支持但本构建不可用 |
| **XML 系（JATS / USPTO / DocLang / MediaWiki / XBRL）** | ✅（需内容匹配 schema） | 真实 JATS 文章实测 71,352 字转换成功。`.xml` 走**内容嗅探**：内容能匹配某个 schema 才识别，否则报 `File format not allowed`。手写的假 XML 就是这个下场——不是格式不支持 |
| DOC / XLS / PPT（旧二进制） | 未测 | 无生成工具 |

## 音视频：docling 原生 ASR 不可用，但 LocalAI ASR 可接入（时间戳需对齐器）

docling 的音频管线默认走 inline whisper，在 Python 3.14 上装不了：

```
whisper is not installed. Unfortunately its dependencies are not yet available for Python 3.14.
```

**但 docling 同时提供了 API 版 ASR**（`docling.datamodel.pipeline_options.ApiAsrOptions`）：
它向 `url` 发 multipart，要求 `response_format=verbose_json` 且返回带时间戳的 `segments`。
docling-serve 没有暴露这个配置（settings 里没有 `asr_*`），要用需要打补丁注入。

### 时间戳必须配强制对齐器

LocalAI 的 `qwen-asr-batched` 后端只有在模型带 **forced aligner** 时才产出 `time_stamps`，
否则退化成单段 `start=0,end=0`（`backend.py` 里 `ts = getattr(r,'time_stamps',None) or []`
→ 空则 append 一个零时长段）。

在 `/models/qwen3-asr-batched.yaml` 的 `options` 加一行即可：

```yaml
options:
    - torch_dtype:fp16
    - attn_implementation:sdpa
    - max_new_tokens:1024
    - max_inference_batch_size:8
    - forced_aligner:Qwen/Qwen3-ForcedAligner-0.6B
```

实测（60 秒中文会议片段）：

| | 无对齐器 | 有对齐器 |
| --- | --- | --- |
| segments | 1 | **23** |
| 时间轴 | 0 → 0 | **0.00 → 60.00s，单调递增** |
| 文本 | 256 字 | 256 字（一致） |
| 耗时 | 12.8–13.0 s | **10.9–11.0 s** |

首次加载会下载 0.6B 对齐器（约 1.2 GB fp16），之后热态不受影响。
注意 `request.timestamp_granularities` 只控制"怎么切分"，没有对齐器时传它无效。

## 音视频（旧说明，保留备查）

```
whisper is not installed. Unfortunately its dependencies are not yet available for Python 3.14.
```

Python 3.14 上 whisper 依赖尚未发布，所以 `InputFormat.AUDIO/VIDEO` 必然 500。
可行路径是 **LocalAI qwen3-asr-batched → VTT → docling**，实测 60 秒音频：

```
转写 256 字，耗时 12–24 秒（含模型加载波动）
```

## 公式与代码增强：改发 MinerU 原生提示词后两者都正常

docling 的 `CodeFormulaVlmModel._get_prompt()` 硬编码发送 `<formula>` / `<code>`，
这是 CodeFormulaV2 / Granite-Docling 的控制标记。MinerU2.5-Pro 用自己的一套阶段提示词
（`\nFormula Recognition:` / `\nText Recognition:` / `\nTable Recognition:`），
收到不认识的标记会回退到无关任务——实测 `<code>` 拿到的是 OTSL 表格标记：

```
<fcel>import csvfrom collections import deque<lcel><nl>
<fcel>def<fcel>moving_average(path, window=5):...
```

`<fcel>` / `<lcel>` / `<nl>` 是 MinerU 采用的 OTSL 表格格式标记
（见 `mineru-vl-utils/post_process/otsl2html.py`），所以代码结构全毁。

修复方式：`deploy/patch-docling.py` 增加一处补丁，在 `DOCLING_MINERU_PROMPTS=1` 时
按元素类型发送 MinerU 原生提示词；关闭时保持原行为，方便切回本地 CodeFormulaV2。

实测（同一份含 Python 代码的 PDF + arXiv 论文）：

| 增强 | 提示词 | 结果 |
| --- | --- | --- |
| 代码 | `\nText Recognition:` | **17 行、含 `def`、缩进完整、无 OTSL** |
| 公式 | `\nFormula Recognition:` | **6 条 LaTeX、无 `\[` 残留** |

## Layout：新模型 egret_large 实测更差，保持 heron

官方提供 5 个 layout 预设，其中 egret 系列是更新的 D-FINE 架构、体积更小
（egret_large 125 MB vs heron 172 MB）。在 4 页中文经营报告上实测：

| 模型 | 检出表格 | 网格 | md 字数 | text 元素 | 耗时 |
| --- | ---: | --- | ---: | ---: | ---: |
| **heron（当前默认）** | **3** | 7×5 / 21×5 / 11×6 | 5946 | 52 | 6.03 s |
| egret_large | **0** | — | 2765 | 165 | 6.03 s |

egret_large 一个表都没检出，且正文被切成 165 个碎片。**速度相同、质量明显更差，保持 heron。**

注意：layout 的自定义预设也有和 chunking 相同的 registry bug——设成
`DOCLING_SERVE_DEFAULT_LAYOUT_PRESET` 会导致启动失败（`No class found with the name ...`），
只能在请求里用 `layout_preset=<id>` 指定。

### 旧版 Office（.doc/.rtf/.xls/.ppt）：用 LibreOffice AppImage 支持

docling 对 `.doc`/`.rtf` 的处理是先转成 DOCX：

```python
if in_doc.format in {InputFormat.DOC, InputFormat.RTF}:
    path_or_stream = convert_to_modern_format(path_or_stream, in_doc.format.value, "docx")
```

`convert_to_modern_format()` 通过 `get_libreoffice_cmd()` 在 PATH 上找 `soffice`，
找不到直接抛 `RuntimeError`。`.xls`→`.xlsx`、`.ppt`→`.pptx` 同理。

**CentOS Stream 10 已移除 LibreOffice**（`microdnf repoquery "libreoffice*"` 报
No package matches），仓库里也没有 catdoc/antiword/unrtf/pandoc。所以构建期改用
上游 AppImage（自包含），解压后裁剪：

| 项 | 体积 |
| --- | ---: |
| AppImage 文件 | 283 MB |
| 解压后 | 736 MB |
| **裁剪后（保留转换所需）** | **538 MB** |
| 额外系统库（nss/nspr/cairo 等 8 个包，27 个 RPM） | 18.5 MB |
| **镜像净增** | **≈ 555 MB** |

裁剪掉：`help`、`share/gallery`、`share/extensions`、`share/wizards`、
`share/template`、`share/config/images_*.zip`。裁剪后转换功能已复测。

**踩坑：容器以 uid 1001 运行且 `/etc/passwd` 里没有该用户**，LibreOffice 无法解析
`$SYSUSERCONFIG`，会报 `User installation could not be completed`。所以
`/usr/local/bin/soffice` 是个包装脚本，显式固定 profile 目录：

```sh
#!/bin/sh
exec /opt/libreoffice/program/soffice -env:UserInstallation=file:///tmp/lo-profile-$$ "$@"
```

按 PID 隔离还可以避免并发请求时 profile 锁冲突。

实测（uid 1001，裁剪后）：`.rtf`→docx、`.doc`↔docx、`.xls`→xlsx、`.ppt`→pptx
全部成功，中文正文/表格/幻灯片内容完整。

### 视频输入：需要 ffmpeg

docling 处理视频时会先抽音轨再交给 ASR，PATH 上没有 ffmpeg 会直接报：

```
FFmpeg is required for video processing but was not found on PATH.
```

CentOS Stream 10 仓库**没有** `ffmpeg-free`，所以镜像里用 johnvansickle 的静态构建，
只保留 `ffmpeg` 本体（77 MB，不要 ffprobe/ffplay）。解压用 Python 的 `tarfile`——
基础镜像里没有 `tar` 命令。

音频输入（wav/m4a 等）**不需要** ffmpeg：`ApiAsrOptions` 那条路径由服务端解码。
但 LocalAI 的 `qwen-asr-batched` 后端原先用 soundfile 解码，而 libsndfile 不认 AAC，
所以 M4A 会静默丢掉全部时间戳；已在后端加 ffmpeg 回退（详见上一节）。
