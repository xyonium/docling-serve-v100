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
