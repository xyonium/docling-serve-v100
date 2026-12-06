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

### 公式增强的两个已知缺陷（P0，配置层无法修复）

子代理审核 + 实测确认，走 API 调 MinerU 时有两条硬缺陷：

**① 模型输出自带 `\[ ... \]`，docling 不剥离，导致导出损坏**

Markdown 实际输出是嵌套的：

```
$$\[\operatorname{Attention}(Q, K, V) = ... \tag {1}\]$$
```

HTML 导出更严重，`\[` 变成 MathML 里的字面元素：

```html
<mrow><mi>\[</mi><mo>Attention</mo>...
```

单页 8 页文档里有 12 处。原因是 `CodeFormulaVlmModel._post_process()` 只删
`</code>` / `</formula>` / `<loc_...>`，不调用 docling 已有的
`strip_math_delimiters()`（那个函数只有 nemotron/lightonocr 等原生适配器在用）。
`\tag{1}` 同理不会被清洗，会作为公式体的一部分进入渲染。

试过用 system prompt 抑制，无效——MinerU 对裸 `<formula>` 稳定输出 `\[\mathbf{A}\]`。

**② 裸 `<formula>` 让模型越界，把正文吃进公式**

实测有一条公式输出 `\mathrm{wherehead_{i}=Attention(...)}` ——
把正文的 "where" 和下一行的 `head_i = ...` 粘成了一个 `\mathrm{}`。
这不是渲染问题，是内容错误。根因是 `_get_prompt()` 硬编码 `<formula>`，
而这是 CodeFormulaV2/Granite-Docling 的控制 token，不是 MinerU 的指令格式。

**可选修法**（都需权衡，未实施）：

| 方案 | 效果 | 代价 |
| --- | --- | --- |
| 加剥离代理（LocalAI 前面 30 行 FastAPI，去掉 `\[ \]` 和 `\tag{}`） | 彻底修复 ①② 的分隔符部分 | 多一个容器 |
| 换官方 `granite_docling` 预设 | 官方路径，`_post_process` 天然干净 | 258M 精度低，且输出带 SynthFormulaNet 的空格 |
| 关闭公式增强，公式留图 | 不损坏 | Markdown 只剩 `<!-- formula-not-decoded -->`，只有 HTML 会回退成图片 |
